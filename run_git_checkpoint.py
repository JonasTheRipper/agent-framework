"""Manual checkpoints, independent of Qwen. Run from framework root."""
import argparse
from pathlib import Path

import yaml
from orchestration.git_manager import GitManager


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--versions-dir", default="versions")
    commands = parser.add_subparsers(dest="command", required=True)
    save = commands.add_parser("save")
    save.add_argument("--message", required=True)
    commands.add_parser("log")
    diff = commands.add_parser("diff")
    diff.add_argument("before")
    diff.add_argument("after")
    restore = commands.add_parser("restore")
    restore.add_argument("commit")
    restore.add_argument("--yes", action="store_true", help="Confirm replacement of the project directory")
    args = parser.parse_args()
    if args.command == "restore" and not args.yes:
        parser.error("Restore requires --yes. Stop all agents and containers first.")
    with Path("config/sandboxes.yaml").open(encoding="utf-8") as file:
        config = yaml.safe_load(file)["sandboxes"]
    manager = GitManager(config["rust"]["workspace"], args.versions_dir,
                         testing_workspace=config["rust_testing"]["workspace"])
    if args.command == "save":
        result = manager.checkpoint(args.project, args.message)
        print(f"Commit: {result.commit}\nChanged: {result.changed}")
    elif args.command == "log":
        print(manager.history(args.project), end="")
    elif args.command == "restore":
        result = manager.restore(args.project, args.commit)
        print(f"Restored: {result.restored_commit}\nPrevious checkpoint: {result.previous_commit}"
              f"\nBackup directory: {result.backup_path}")
    else:
        print(manager.diff(args.project, args.before, args.after), end="")


if __name__ == "__main__":
    main()
