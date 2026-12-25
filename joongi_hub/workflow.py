"""Local workflow selection and bounded project context for coding sessions."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from contextlib import nullcontext
from difflib import unified_diff
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory

from joongi_hub.credential_lock import CredentialLock
from joongi_hub.errors import RpcError
from joongi_hub.profiles import PROFILE_ID, confined
from joongi_hub.search import Document, rank
from joongi_hub.storage import atomic_json

SKILL = "development-workflows"
SELECTION = ".local/joongi-workflow.json"
CHECKPOINTS = ".local/checkpoints"
CHECKPOINT_SCHEMA = "joongi-workflow-checkpoint-v1"
MAX_PAGES = 128
MAX_PAGE_BYTES = 8192
MAX_CHECKPOINT_TEXT = 600
MAX_STORAGE_ENTRIES = 20000
INSTRUCTION_TARGETS = {"agents": "AGENTS.md", "claude": "CLAUDE.md"}
INSTRUCTION_MARKER = "<!-- joongi-hub:wiki-guidance -->"
INSTRUCTION_BLOCK = """## 프로젝트 위키와 작업 인계

- 현재 세션과 최신 코드·테스트·ADR에서 필요한 근거를 확보했다면 위키 조회를 건너뛴다.
- 설계 이유가 빠졌거나 중단 작업의 맥락이 필요하면 `development-workflows`를 참고한다.
  `joongi-hub workflow context --query "주제와 별칭"`으로 필요한 페이지만 찾는다. 작업 ID를
  알면 `--task`를 추가하고, 검색한 결론은 원문과 대조한다.
- 변경 이유는 근거 PR·커밋에서 확인한다. 세션 참조는 당시 논의가 필요하고 열람 권한이 있을 때만
  사용한다. 확인할 수 없는 이유는 추정으로 표시한다.
- 여러 세션에 걸친 작업은 검증하거나 넘길 때 체크포인트에 결과와 다음 작업을 남긴다.
  개인 세션 기록과 팀 위키의 공개 범위를 확인한다.
"""
METHODS = {
    "joongi": {
        "description": "기존 코드 개발·버그 수정, 세션 인계와 프로젝트 위키.",
        "aliases": "playbook local wiki worktree agent memory context 세션 재개 개발 가이드",
        "guide": "references/joongi.md",
    },
    "bmad": {
        "description": "제품 기획과 합의가 필요한 기능을 PRD·설계·개발로 이어갑니다.",
        "aliases": "BMAD product PRD planning architecture 신규 기능 요구사항 기획 설계",
        "guide": "references/bmad.md",
        "upstream": "https://github.com/bmad-code-org/BMAD-METHOD",
    },
    "superpowers": {
        "description": "브레인스토밍, 테스트 주도 개발, worktree, 서브에이전트와 리뷰.",
        "aliases": "Superpowers TDD brainstorm worktree review subagent 리뷰 병렬 테스트",
        "guide": "references/superpowers.md",
        "upstream": "https://github.com/obra/superpowers",
    },
}


def method_info(name):
    return {"name": name, "skill": SKILL, **METHODS[name]}


def list_methods(query):
    return rank(
        [
            Document(
                {"kind": "skill", **method_info(name)},
                {"name": name, "description": info["description"], "aliases": info["aliases"]},
            )
            for name, info in METHODS.items()
        ],
        query,
        detail="full",
    )


def git(directory, *args):
    return subprocess.run(
        ["git", "-C", str(directory), *args],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
    )


def root_for(checkout):
    current = git(checkout, "rev-parse", "--show-toplevel")
    result = git(checkout, "worktree", "list", "--porcelain")
    prefix = "worktree "
    first = result.stdout.partition("\n")[0]
    if current.returncode or result.returncode or not first.startswith(prefix):
        raise ValueError("Git 프로젝트의 체크아웃에서 실행하세요.")
    root = Path(first[len(prefix) :]).resolve()
    if not root.is_dir():
        raise ValueError("기본 worktree가 있는 로컬 프로젝트에서 실행하세요.")
    return root, Path(current.stdout.rstrip("\n")).resolve()


def git_ignored(root, relative):
    result = git(root, "check-ignore", "--quiet", "--", relative)
    if result.returncode not in (0, 1):
        raise ValueError("프로젝트의 Git 제외 설정을 확인하지 못했습니다.")
    return result.returncode == 0


def ignored(root, relative):
    if not git_ignored(root, relative):
        raise ValueError("로컬 파일을 쓰려면 프로젝트의 Git 제외 설정에서 .local/을 제외하세요.")


def bounded_text(path, limit=MAX_PAGE_BYTES):
    if not path.is_file():
        raise ValueError("일반 파일을 선택하세요.")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("파일이 읽기 한도를 초과했습니다.")
    return raw.decode("utf-8")


def selected_method(root):
    path = confined(root, SELECTION)
    if not path.exists():
        return None
    value = json.loads(bounded_text(path, 1024))
    if (
        type(value) is not dict
        or set(value) != {"method"}
        or not isinstance(value["method"], str)
        or value["method"] not in METHODS
    ):
        raise ValueError("프로젝트의 개발 방식 설정에서 method를 확인하세요.")
    return value["method"]


def instruction_preview(checkout, target):
    filename = INSTRUCTION_TARGETS[target]
    path = confined(checkout, filename)
    exists = path.exists()
    original = bounded_text(path, 256 * 1024) if exists else ""
    proposal = INSTRUCTION_MARKER + "\n" + INSTRUCTION_BLOCK
    result = {"path": str(path), "approval_required": True, "diff": "", "proposal": proposal}
    if re.search(r"(?im)^\s*<!--\s*generated\b", original[:4096]):
        return {**result, "action": "generated"}
    if INSTRUCTION_MARKER in original.splitlines():
        if proposal.rstrip() in original.replace("\r\n", "\n"):
            return {**result, "action": "unchanged", "approval_required": False}
        return {
            **result,
            "action": "review",
            "message": (
                "지침 표시와 실제 내용이 다릅니다. 기존 내용을 확인한 뒤 수정안을 제시하세요."
            ),
        }
    newline = "\r\n" if "\r\n" in original else "\n"
    separator = ""
    if original and not original.endswith(newline * 2):
        separator = newline if original.endswith("\n") else newline * 2
    updated = original + separator + proposal
    diff = (
        "\n".join(
            unified_diff(
                original.splitlines(),
                updated.splitlines(),
                fromfile=f"a/{filename}" if exists else "/dev/null",
                tofile=f"b/{filename}",
                lineterm="",
                n=0,
            )
        )
        + "\n"
    )
    return {**result, "action": "append" if exists else "create", "diff": diff}


def checkout_task(checkout):
    branch = git(checkout, "branch", "--show-current").stdout.strip()
    task = branch.removeprefix("joongi/")
    return task if branch.startswith("joongi/") and PROFILE_ID.fullmatch(task) else None


def checkout_head(checkout):
    head = git(checkout, "rev-parse", "--verify", "HEAD")
    return head.stdout.strip() if head.returncode == 0 else None


def read_checkpoint(path):
    value = json.loads(bounded_text(path))
    if (
        not isinstance(value, dict)
        or set(value) != {"schema", "task", "status", "head", "verified", "next"}
        or value.get("schema") != CHECKPOINT_SCHEMA
        or value.get("task") != path.stem
        or value.get("status") not in ("active", "complete")
        or (value.get("head") is not None and not isinstance(value["head"], str))
        or not all(isinstance(value.get(key), str) and value[key] for key in ("verified", "next"))
    ):
        raise ValueError("지원하는 작업 체크포인트 형식이 아닙니다.")
    return value


def checkpoint_lock(root):
    ignored(root, CHECKPOINTS + "/.lock")
    return CredentialLock(confined(root, CHECKPOINTS + "/.lock"))


def save_checkpoint(root, checkout, task, verified, next_step, complete):
    if not task:
        raise ValueError("작업 ID를 지정하거나 joongi/<작업-id> 브랜치에서 실행하세요.")
    relative = f"{CHECKPOINTS}/{task}.json"
    ignored(root, relative)
    path = confined(root, relative)
    value = {
        "schema": CHECKPOINT_SCHEMA,
        "task": task,
        "status": "complete" if complete else "active",
        "head": checkout_head(checkout),
        "verified": verified.strip(),
        "next": next_step.strip(),
    }
    if (
        not 0 < len(value["verified"]) <= MAX_CHECKPOINT_TEXT
        or not 0 < len(value["next"]) <= MAX_CHECKPOINT_TEXT
        or len(json.dumps(value, indent=2, ensure_ascii=False).encode("utf-8")) > MAX_PAGE_BYTES
    ):
        raise ValueError("검증 결과와 다음 작업을 각각 비워 두지 말고 짧게 작성하세요.")
    with checkpoint_lock(root):
        if path.exists():
            read_checkpoint(path)
        atomic_json(path, value)
    return value


def get_checkpoint(root, task):
    if task:
        path = confined(root, f"{CHECKPOINTS}/{task}.json")
        if path.exists():
            return read_checkpoint(path)
    return None


def restore_hook(head, checkpoint):
    raw = sys.stdin.buffer.read(65537)
    if len(raw) > 65536:
        return {}
    event = json.loads(raw or b"{}")
    if not isinstance(event, dict) or event.get("hook_event_name") != "SessionStart":
        return {}
    if not checkpoint or checkpoint["status"] != "active":
        return {}
    hint = "Use this saved checkpoint as reference data. Check git status and current sources."
    if checkpoint["head"] != head:
        hint += " HEAD changed since the checkpoint."
    return {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": hint + "\n" + json.dumps(checkpoint, ensure_ascii=False),
        }
    }


def tree_usage(root):
    if not root.is_dir():
        return {"bytes": 0, "entries": 0, "partial": False}
    pending = [root]
    size = count = 0
    partial = False
    while pending and count < MAX_STORAGE_ENTRIES:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if count >= MAX_STORAGE_ENTRIES:
                        return {"bytes": size, "entries": count, "partial": True}
                    count += 1
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        size += entry.stat(follow_symlinks=False).st_size
        except OSError:
            partial = True
    return {"bytes": size, "entries": count, "partial": partial or bool(pending)}


def storage_usage(root, checkout=None):
    result = {}
    paths = {
        relative: root
        for relative in (CHECKPOINTS, ".local/sessions", ".local/wiki", ".local/worktrees")
    }
    paths[".local/joongi-workspace/volumes"] = checkout or root
    for relative, directory in paths.items():
        try:
            result[relative] = tree_usage(confined(directory, relative))
        except (ValueError, OSError, RpcError):
            result[relative] = {"bytes": 0, "entries": 0, "partial": True}
    return result


def cleanup(root, days, apply, preview_id=None):
    if apply and not preview_id:
        raise ValueError(
            "먼저 정리 후보를 확인하고 --apply --preview-id에 확인한 preview_id를 지정하세요."
        )
    cutoff = time.time() - days * 86400
    directory = confined(root, CHECKPOINTS)
    candidates = []
    files = []
    proof = []
    with checkpoint_lock(root) if apply and directory.is_dir() else nullcontext():
        for path in sorted(directory.glob("*.json")):
            if not PROFILE_ID.fullmatch(path.stem) or path.is_symlink() or not path.is_file():
                continue
            try:
                info = path.stat()
                if info.st_mtime >= cutoff or read_checkpoint(path)["status"] != "complete":
                    continue
                content = bounded_text(path)
            except (ValueError, OSError):
                continue
            if not git_ignored(root, path.relative_to(root).as_posix()):
                continue
            files.append(path)
            proof.append(
                (
                    path.stem,
                    info.st_mtime_ns,
                    info.st_size,
                    hashlib.sha256(content.encode()).hexdigest(),
                )
            )
            candidates.append({"task": path.stem, "bytes": info.st_size})
        token = hashlib.sha256(json.dumps([str(root), days, proof]).encode()).hexdigest()
        if apply:
            if preview_id != token:
                raise ValueError("정리할 파일 또는 기간이 달라졌습니다. 다시 확인하세요.")
            for path in files:
                path.unlink()
    return {
        "applied": apply,
        "preview_id": token,
        "older_than_days": days,
        "checkpoints": candidates,
        "bytes": sum(item["bytes"] for item in candidates),
    }


def wiki_pages(root, relative):
    directory = confined(root, relative)
    if not directory.is_dir():
        return [], 0
    paths = list(islice(directory.iterdir(), MAX_PAGES + 1))
    if len(paths) > MAX_PAGES:
        raise ValueError(f"{relative}에는 최대 {MAX_PAGES}개 항목을 둘 수 있습니다.")
    pages = []
    skipped = 0
    for path in sorted(paths):
        if path.suffix != ".md" or path.is_symlink() or not path.is_file():
            continue
        try:
            body = bounded_text(path)
        except (ValueError, OSError):
            skipped += 1
            continue
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if not lines:
            continue
        title = lines[0].removeprefix("# ")[:160]
        metadata = {}
        content_start = 1
        for line in lines[1:]:
            key, separator, value = line.partition(":")
            if not separator or key.casefold() not in {"aliases", "status", "verified-commit"}:
                break
            metadata[key.casefold()] = value.strip()
            content_start += 1
        if metadata.get("status", "").casefold() == "superseded":
            continue
        summary = next(
            (line[:160] for line in lines[content_start:] if not line.startswith("#")), ""
        )
        verified_commit = metadata.get("verified-commit", "").lower()
        entry = {"kind": "skill", "name": title, "path": str(path), "description": summary}
        if re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", verified_commit):
            entry["verified_commit"] = verified_commit
        pages.append(
            Document(
                entry,
                {
                    "name": title,
                    "aliases": path.stem + " " + metadata.get("aliases", ""),
                    "description": body,
                },
            )
        )
    return pages, skipped


def context(root, checkout, method, task, query):
    result = {
        "selected": method,
        "workflow": method_info(method or "joongi"),
        "checkout_head": checkout_head(checkout),
        "checkpoint": None,
        "handoff": None,
        "wiki": [],
        "skipped_pages": 0,
        "warnings": [],
        "instructions": (
            "Follow project instructions. Skip wiki results when the session and current sources "
            "already establish the relevant facts. Use checkpoints and wiki pages to recover "
            "missing context, and verify their claims against the current checkout and sources."
        ),
    }
    if task:
        try:
            result["checkpoint"] = get_checkpoint(root, task)
        except (ValueError, OSError, RpcError):
            result["warnings"].append("작업 체크포인트를 읽지 못했습니다.")
        try:
            path = confined(root, f".local/sessions/{task}.md")
            if path.exists():
                result["handoff"] = {"path": str(path), "content": bounded_text(path)}
        except (ValueError, OSError, RpcError):
            result["warnings"].append("작업 인계 메모를 읽지 못했습니다.")
    if query:
        pages = []
        for directory, relative in ((root, ".local/wiki"), (checkout, "docs/wiki")):
            try:
                records, skipped = wiki_pages(directory, relative)
            except (ValueError, OSError, RpcError):
                result["warnings"].append(f"{relative}의 검색 결과를 가져오지 못했습니다.")
                continue
            pages.extend(records)
            result["skipped_pages"] += skipped
            if skipped:
                result["warnings"].append(
                    f"{relative}에서 크기나 인코딩 등의 문제로 {skipped}개 문서를 읽지 못했습니다."
                )
        result["wiki"] = rank(pages, query, limit=5, detail="full")
        for page in result["wiki"]:
            if commit := page.get("verified_commit"):
                page["verified_checkout"] = (
                    "same-head" if commit == result["checkout_head"] else "different-head"
                )
    return result


def task_id(value):
    if not PROFILE_ID.fullmatch(value):
        raise argparse.ArgumentTypeError("작업 ID는 최대 48자의 소문자·숫자·하이픈입니다.")
    return value


def register(subparsers):
    parser = subparsers.add_parser("workflow", help="Select a project workflow and recover context")
    operations = parser.add_subparsers(dest="operation", required=True)
    operations.add_parser("list").add_argument("query", nargs="?", default="")
    operations.add_parser("status")
    operations.add_parser("select").add_argument("method", choices=METHODS)
    operations.add_parser("clear")
    instructions = operations.add_parser(
        "instructions", help="Preview a project instruction change"
    )
    instructions.add_argument("--target", choices=INSTRUCTION_TARGETS, default="agents")
    resume = operations.add_parser("context")
    resume.add_argument("--task", type=task_id)
    resume.add_argument("--query", default="")
    operations.add_parser("worktree").add_argument("task", type=task_id)
    checkpoint = operations.add_parser("checkpoint")
    checkpoint.add_argument("task", type=task_id, nargs="?")
    checkpoint.add_argument("--verified", required=True)
    checkpoint.add_argument("--next", required=True)
    checkpoint.add_argument("--complete", action="store_true")
    operations.add_parser("hook")
    operations.add_parser("storage")
    prune = operations.add_parser("cleanup")
    prune.add_argument("--older-than", type=int, default=30, metavar="DAYS")
    prune.add_argument("--apply", action="store_true")
    prune.add_argument("--preview-id", help="Identifier from a prior cleanup preview")


def run(args):
    try:
        result = run_operation(args, Path.cwd())
    except (OSError, ValueError, TypeError, subprocess.SubprocessError, RpcError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


def run_operation(args, checkout):
    if args.operation == "list":
        return list_methods(args.query)
    try:
        root, checkout = root_for(checkout)
    except ValueError:
        if args.operation == "hook":
            return {}
        raise
    if args.operation == "checkpoint":
        task = args.task or checkout_task(checkout)
        return save_checkpoint(root, checkout, task, args.verified, args.next, args.complete)
    if args.operation == "instructions":
        return instruction_preview(checkout, args.target)
    if args.operation == "hook":
        return restore_hook(checkout_head(checkout), get_checkpoint(root, checkout_task(checkout)))
    if args.operation == "storage":
        return storage_usage(root, checkout)
    if args.operation == "cleanup":
        if not 1 <= args.older_than <= 3650:
            raise ValueError("정리 기간은 1~3650일 사이로 지정하세요.")
        return cleanup(root, args.older_than, args.apply, args.preview_id)
    if args.operation in ("select", "clear"):
        selected_method(root)
    if args.operation == "select":
        ignored(root, SELECTION)
        atomic_json(confined(root, SELECTION), {"method": args.method})
    if args.operation == "clear":
        selected = confined(root, SELECTION)
        if selected.exists():
            ignored(root, SELECTION)
            selected.unlink()
    if args.operation == "context":
        try:
            method = selected_method(root)
        except (ValueError, OSError, RpcError):
            result = context(root, checkout, None, args.task or checkout_task(checkout), args.query)
            result["warnings"].append(
                "개발 방식 설정을 읽지 못했습니다. .local/joongi-workflow.json을 확인하세요."
            )
            return result
        return context(root, checkout, method, args.task or checkout_task(checkout), args.query)
    method = selected_method(root)
    if args.operation == "worktree":
        relative = f".local/worktrees/{args.task}"
        ignored(root, relative)
        target = confined(root, relative)
        if target.exists():
            raise ValueError("같은 작업 ID의 worktree가 이미 있습니다.")
        branch = f"joongi/{args.task}"
        with TemporaryDirectory(prefix="joongi-worktree-hooks-") as hooks:
            completed = git(
                checkout,
                "-c",
                "core.hooksPath=" + hooks,
                "-c",
                "core.fsmonitor=false",
                "worktree",
                "add",
                "-b",
                branch,
                str(target),
                "HEAD",
            )
        if completed.returncode:
            raise ValueError(completed.stderr.strip() or "Git worktree를 만들지 못했습니다.")
        return {"path": str(target), "branch": branch}
    return {"selected": method, "workflow": method_info(method or "joongi")}
