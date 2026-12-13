# GitHub Repository Manager v4.0

A colorful terminal menu for git + GitHub CLI. One file, Python 3.8+, no pip packages.

## Run

Termux:

    pkg update && pkg install python git gh
    python gm.py

Linux / macOS: `python3 gm.py`  •  Windows: `python gm.py`

Options: `--help`, `--version`, `--no-color`, `--no-anim`

## Features

- Create a repository, with optional README, .gitignore and license
- Update: add + update, selected files, or exact sync; choose or create a branch
- Colored change preview before every upload
- Secret scanner and 100 MB file check
- History, undo last commit, delete files
- Clone or ZIP download, backup before deleting
- Description, visibility, topics, rename, archive
- Releases, issues, search and fork
- Branches, pull requests, GitHub Actions, secrets, collaborators
- File viewer, star, gists, dashboard, backup all
- Animated spinners, ticks and banner (can be turned off)
- Themes, saved settings, activity log, doctor, built-in guides

## First upload

1. Menu 1, Create repository.
2. Enter a name and your project folder.
3. Check the preview, then confirm.

## Upload modes

| Mode | Adds / updates | Deletes on GitHub |
|---|---|---|
| Add + update | yes | no |
| Selected | only chosen paths | no |
| Exact sync | yes | yes, files missing locally |

## Safety

The scanner catches common secrets only. If a token was ever pushed, revoke it.
Deleting a repository needs: `gh auth refresh -h github.com -s delete_repo`
