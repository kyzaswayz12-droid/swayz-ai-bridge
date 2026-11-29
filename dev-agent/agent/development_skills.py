"""Route a development task to an offline skill or prepare a request for advice."""
import argparse
import ast
from dataclasses import dataclass
from difflib import unified_diff
import json
from pathlib import Path, PurePosixPath
import re


@dataclass(frozen=True)
class Skill:
    name: str
    version: int
    purpose: str


MODULE_DOCSTRING = Skill("python.module-docstring", 1, "Add a missing Python module docstring")
SKILLS = (MODULE_DOCSTRING,)


def _advice(task, reason):
    return {
        "state": "advice_needed",
        "reason": reason,
        "request": {
            "task": task,
            "question": "Suggest the smallest code change and an offline test that verifies it.",
        },
    }


def _docstring_patch(repository, path, description):
    if not path or not re.fullmatch(r"[\w./-]+\.py", path, re.ASCII):
        raise ValueError("Use a repository-relative Python file path")
    relative = PurePosixPath(path)
    if relative.is_absolute() or ".." in relative.parts or str(relative) != path:
        raise ValueError("Use a canonical repository-relative path")
    if not description or not description.strip() or "\n" in description or "\r" in description:
        raise ValueError("Provide a one-line docstring")

    root = repository.resolve(strict=True)
    target = root / relative
    if target.resolve(strict=True) != target or not target.is_file():
        raise ValueError("The target must be a regular file within the repository")
    with target.open(encoding="utf-8", newline="") as stream:
        original = stream.read()
    original_tree = ast.parse(original, filename=path)
    if ast.get_docstring(original_tree, clean=False) is not None:
        return {"state": "already_present"}

    lines = original.splitlines(keepends=True)
    offset = 0
    for line in lines:
        if line.strip() and not line.lstrip().startswith("#"):
            break
        offset += len(line)
    newline = "\r\n" if "\r\n" in original else "\n"
    before, after = original[:offset], original[offset:]
    separator = newline if before and not before.endswith("\n") else ""
    proposed = before + separator + repr(description) + newline + after

    verified_tree = ast.parse(proposed, filename=path)
    if ast.get_docstring(verified_tree, clean=False) != description:
        raise ValueError("The proposed docstring did not pass verification")
    verified_tree.body.pop(0)
    if ast.dump(verified_tree) != ast.dump(original_tree):
        raise ValueError("The proposal changed code beyond the docstring")
    patch_lines = unified_diff(lines, proposed.splitlines(keepends=True), f"a/{path}", f"b/{path}")
    patch = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                    for line in patch_lines)
    return {"state": "patch_ready", "patch": patch, "checks": ["syntax", "unchanged_ast_except_docstring"]}


def route_development(task, *, repository, skill_name=None, path=None, description=None):
    """Return a reviewable local result or a request the caller may send for help."""
    if not task or not task.strip():
        raise ValueError("Provide a development task")
    if skill_name != MODULE_DOCSTRING.name:
        return _advice(task, "no_matching_local_skill")

    try:
        result = _docstring_patch(repository, path, description)
    except (OSError, SyntaxError, ValueError) as exc:
        return {"state": "local_rejected", "reason": type(exc).__name__}
    return {**result, "skill": MODULE_DOCSTRING.name, "skill_version": MODULE_DOCSTRING.version}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    run = commands.add_parser("run")
    run.add_argument("--repository", required=True, type=Path)
    run.add_argument("--skill")
    run.add_argument("--path")
    run.add_argument("--description")
    run.add_argument("task")
    args = parser.parse_args()
    if args.command == "list":
        result = [{"name": skill.name, "version": skill.version, "purpose": skill.purpose}
                  for skill in SKILLS]
    else:
        result = route_development(args.task, repository=args.repository, skill_name=args.skill,
                                   path=args.path, description=args.description)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
