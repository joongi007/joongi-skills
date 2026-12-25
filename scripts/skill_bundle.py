"""Safe file operations for the stand-alone skill packager."""

import argparse
import hashlib
import json
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

if __package__:
    from scripts.install_manager import public_files
else:
    from install_manager import public_files


def files(source):
    found = sorted(public_files(source, reject_links=True))
    if Path("SKILL.md") not in found:
        raise ValueError("Missing skill manifest")
    return found


def stamp(bundle):
    items = [(entry.filename, entry.file_size, entry.CRC) for entry in bundle.infolist()]
    return b"joongi-skills/v1:" + hashlib.sha256(json.dumps(items).encode()).hexdigest().encode()


def managed(path):
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with zipfile.ZipFile(path) as bundle:
            return bundle.comment == stamp(bundle) and path.stem + "/SKILL.md" in bundle.namelist()
    except (OSError, zipfile.BadZipFile):
        return False


def build(source, output):
    if output.is_symlink():
        raise ValueError("The output directory cannot be a symlink")
    output.mkdir(parents=True, exist_ok=True)
    target = output / (source.name + ".skill")
    if target.is_symlink() or (target.exists() and not managed(target)):
        raise ValueError(f"Move the existing unmanaged bundle aside before building: {target}")
    entries = files(source)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        stage = Path(temp) / target.name
        # Release tarballs use the Unix epoch, earlier than ZIP's minimum year.
        with zipfile.ZipFile(stage, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as archive:
            for relative in entries:
                archive.write(source / relative, arcname=(Path(source.name) / relative).as_posix())
            archive.comment = stamp(archive)
        os.replace(stage, target)


def install(source, project):
    project = project.resolve(strict=True)
    parent = project / ".claude/skills"
    dest = parent / source.name
    if dest.resolve() != dest or dest.is_symlink():
        raise ValueError(f"Refusing a linked destination: {dest}")
    entries = files(source)
    if dest.exists():
        existing = list(dest.rglob("*"))
        if (
            dest.is_dir()
            and all(not path.is_symlink() for path in existing)
            and {p.relative_to(dest) for p in existing if not p.is_dir()} == set(entries)
            and all(
                (dest / p).is_file() and (dest / p).read_bytes() == (source / p).read_bytes()
                for p in entries
            )
        ):
            return
        raise ValueError(
            f"Existing project skill differs. Review it and move it aside first: {dest}"
        )
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as temp:
        stage = Path(temp) / source.name
        for relative in entries:
            target = stage / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / relative, target)
        stage.rename(dest)


def clean(output):
    if output.is_symlink():
        raise ValueError("The output directory cannot be a symlink")
    for target in output.glob("*.skill"):
        if managed(target):
            target.unlink()
            print("Removed", target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["files", "build", "install", "clean"])
    parser.add_argument("path", type=Path)
    parser.add_argument("destination", nargs="?", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "clean":
            clean(args.path)
        elif args.action == "files":
            for entry in files(args.path):
                print((Path(args.path.name) / entry).as_posix())
        elif not args.destination:
            parser.error("Missing destination")
        elif args.action == "build":
            build(args.path, args.destination)
        else:
            install(args.path, args.destination)
    except (ValueError, OSError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
