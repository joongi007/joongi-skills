#!/usr/bin/env python3
"""Run repository-wide lint and format checks, or apply the formatters."""

import argparse
import json
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = Path("scripts/quality")
GENERATED = {
    Path("AGENTS.md"),
    Path("examples/apps/demo-view.js"),
    Path("joongi_hub/static/apps-host.js"),
    Path("docs/development/mutation-report.json"),
    Path("examples/code-graph/review-graph-verification.json"),
    Path("examples/code-graph/verification.json"),
    Path("refs/catalog-search-lab/results-2026-11-19.json"),
}


def sources():
    """Include new files before staging and ignore local, generated and vendored files."""
    listing = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT
    )
    paths = sorted({Path(entry.decode()) for entry in listing.split(b"\0") if entry})
    return [
        path
        for path in paths
        if (ROOT / path).is_file()
        and not (ROOT / path).is_symlink()
        and path not in GENERATED
        and not {"_vendor", ".local"}.intersection(path.parts)
        and path.name != "package-lock.json"
    ]


def run(tool, *args, node=False):
    executable = ROOT / "node_modules/.bin" / tool if node else shutil.which(tool)
    if not executable or not Path(executable).is_file():
        print(f"Missing quality tool: {tool}. See docs/development/02-quality.md.", flush=True)
        return False
    return subprocess.run([executable, *args], cwd=ROOT, check=False).returncode == 0


def unique_json_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def check_text(paths, write):
    """Keep Markdown breaks, prose wrapping and assembly layout intact."""
    valid = True
    for path in paths:
        absolute = ROOT / path
        data = absolute.read_bytes()
        try:
            text = data.decode("utf-8")
            if path.suffix == ".json":
                json.loads(text, object_pairs_hook=unique_json_keys)
        except ValueError as exc:
            print(f"{path}: {exc}", flush=True)
            valid = False
            continue
        if path.suffix == ".json":
            continue  # Prettier owns the JSON layout.
        formatted = text.replace("\r\n", "\n").rstrip("\n")
        if formatted:
            formatted += "\n"
        if text != formatted:
            if write:
                absolute.write_bytes(formatted.encode("utf-8"))
            else:
                print(f"{path}: use LF and one final newline", flush=True)
                valid = False
    return valid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="apply formatting")
    parser.add_argument(
        "--scope", choices=("all", "posix", "powershell"), default="all", help="checks to run"
    )
    args = parser.parse_args()
    all_paths = sources()

    def select(*suffixes):
        return [f"./{path.as_posix()}" for path in all_paths if path.suffix in suffixes]

    results = []
    if args.scope != "powershell":
        python = select(".py")
        javascript = select(".js", ".cjs", ".mjs")
        shell = select(".sh")
        toml = select(".toml")
        assembly = select(".s")
        web = select(".js", ".cjs", ".mjs", ".css", ".html", ".json", ".yml", ".yaml")
        text = [path for path in all_paths if path.suffix in {".md", ".s", ".json"}]
        results.extend(
            [
                check_text(text, args.write),
                run("ruff", "format", *([] if args.write else ["--check"]), *python),
                run("shfmt", "-ln", "bash", "-i", "2", "-ci", "-w" if args.write else "-d", *shell),
                run("taplo", "fmt", *([] if args.write else ["--check"]), *toml, node=True),
                run(
                    "prettier",
                    "--config",
                    CONFIG / "prettier.json",
                    "--write" if args.write else "--check",
                    *web,
                    node=True,
                ),
            ]
        )
        if not args.write:
            results.extend(
                [
                    run("ruff", "check", *python),
                    run("eslint", "--config", CONFIG / "eslint.config.mjs", *javascript, node=True),
                    run(
                        "stylelint",
                        "--config",
                        CONFIG / "stylelint.json",
                        *select(".css"),
                        node=True,
                    ),
                    run("shellcheck", *shell),
                    run("actionlint", "-pyflakes="),
                    run("taplo", "lint", *toml, node=True),
                    run(sys.executable, "-B", "scripts/check_docs.py"),
                    run("bash", "build.sh", "--check"),
                ]
            )
            # The tracked GNU as fixtures target the i386 compatibility path.
            assembler = "as" if platform.machine() == "x86_64" else "i686-linux-gnu-as"
            with tempfile.TemporaryDirectory() as directory:
                for index, path in enumerate(assembly):
                    results.append(
                        run(assembler, "--32", path, "-o", Path(directory) / f"{index}.o")
                    )
    if args.scope != "posix":
        results.append(
            run(
                "pwsh",
                "-NoLogo",
                "-NoProfile",
                "-File",
                CONFIG / "powershell.ps1",
                *(["-Write"] if args.write else []),
                *select(".ps1"),
            )
        )
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
