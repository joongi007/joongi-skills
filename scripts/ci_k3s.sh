#!/usr/bin/env bash
# Only on an isolated GitHub-hosted runner. No access to other kubeconfigs or Docker contexts.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
[[ ${RUNNER_OS:-} == Linux && ${RUNNER_ARCH:-} == X64 ]]
runtime=$(mktemp -d "${RUNNER_TEMP:?}/jh-k3s-XXXXXX")
chmod 700 "$runtime"
export KUBECONFIG="$runtime/admin.yaml"
export PATH="$runtime:$PATH"
binary="$runtime/k3s"
curl -fsSL --retry 3 'https://github.com/k3s-io/k3s/releases/download/v1.37.4%2Bk3s1/k3s' -o "$binary"
echo "ad6b0a993104a25431e33689048daa021c446e0dbe084da22ab3efe4cea65107  $binary" | sha256sum --check
chmod 755 "$binary"
ln -s "$binary" "$runtime/kubectl"
sudo "$binary" server --disable=traefik,servicelb,local-storage --node-name jh-ci --write-kubeconfig "$KUBECONFIG" --write-kubeconfig-mode=600 --log "$runtime/cluster.log" &
pid=$!
cleanup_cluster() {
  sudo kill -TERM "$pid" 2>/dev/null || true
  wait "$pid" || true
}
trap cleanup_cluster EXIT
for _ in {1..80}; do
  if sudo test -s "$KUBECONFIG"; then
    sudo chown "$(id -u):$(id -g)" "$KUBECONFIG"
    if kubectl get --raw /readyz >/dev/null 2>&1; then break; fi
  fi
  sleep 2
done
# The API server may be ready before kubelet has registered this node.
kubectl wait node/jh-ci --for=create --timeout=120s
kubectl wait node/jh-ci --for=condition=Ready --timeout=120s
images=$(python -B -c 'from tests.test_workspace_live import PY,PG,VK; print(PY, PG,VK,sep="\n")')
while IFS= read -r image; do
  sudo "$binary" crictl pull "$image" || sudo "$binary" crictl pull "$image"
done <<<"$images"
for _ in {1..45}; do
  if kubectl top node jh-ci >/dev/null 2>&1; then break; fi
  sleep 2
done
kubectl top node jh-ci
export JOONGI_TEST_DISPOSABLE_BACKEND=k3s
python -B -m unittest -v tests.test_workspace_live
