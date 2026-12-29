import ast
import os
import re
import stat
import subprocess
import config
import sys


def safe_literal_eval(node):
    try:
        return ast.literal_eval(node)
    except ValueError:
        return None


def get_assignments(filename):
    with open(filename) as f:
        tree = ast.parse(f.read(), filename)

    assignments = {
        node.targets[0].id: safe_literal_eval(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
    }
    return assignments


def update_config(current_config, example_config):
    current_assignments = get_assignments(current_config)
    example_assignments = get_assignments(example_config)

    missing_assignments = {var: value for var, value in example_assignments.items() if var not in current_assignments}

    if missing_assignments:
        with open(current_config, 'ab+') as f:  # Open the file in binary mode
            f.seek(-1, os.SEEK_END)  # Move the cursor to the last character
            last_char = f.read(1)  # Read the last character

        # If the last character is not a newline, write a newline
        if last_char != b'\n':
            with open(current_config, 'a') as f:  # Open the file in text mode
                f.write('\n')

        # Write the missing assignments
        with open(current_config, 'a') as f:
            for var, value in missing_assignments.items():
                f.write('{} = {!r}\n'.format(var, value))


def display_config_differences(current_config, example_config, display=True):
    current_assignments = get_assignments(current_config)
    example_assignments = get_assignments(example_config)

    missing_assignments = {var: value for var, value in example_assignments.items() if var not in current_assignments}

    if missing_assignments:
        if display: 
            print("Missing variables:")
            for var, value in missing_assignments.items():
                print('\n{} = {!r}'.format(var, value))
        return True
    else:
        return False


def ensure_git_safe_directory(script_dir):
    """Mark the repo as a safe directory for the current user (idempotent).

    The service may run as root while the repo is owned by another user. Without
    this, modern git refuses describe/ls-remote/pull with a 'dubious ownership'
    error, which silently breaks the version check and the update button.
    """
    # git only honours the top level of the repo, not a subdirectory such as src/
    repo_dir = os.path.abspath(script_dir)
    while not os.path.exists(os.path.join(repo_dir, '.git')):
        parent = os.path.dirname(repo_dir)
        if parent == repo_dir:
            return
        repo_dir = parent

    try:
        current = subprocess.run(['/usr/bin/git', 'config', '--global', '--get-all', 'safe.directory'],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        entries = current.stdout.splitlines()
        if repo_dir in entries or '*' in entries:
            return

        # git replaces the file on write, so as root it would take ownership of the
        # user's ~/.gitconfig (the service sets HOME to the user's home): restore it.
        gitconfig = os.path.expanduser('~/.gitconfig')
        owner = os.stat(gitconfig if os.path.exists(gitconfig) else os.path.dirname(gitconfig))
        subprocess.run(['/usr/bin/git', 'config', '--global', '--add', 'safe.directory', repo_dir],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if os.geteuid() == 0 and os.path.exists(gitconfig):
            os.chown(gitconfig, owner.st_uid, owner.st_gid)
    except Exception as e:
        print("Warning: could not set git safe.directory: {}".format(e))


def check_git_version_remote(script_dir):
    # --refs drops the peeled "^{}" entries git lists for annotated tags, which would
    # otherwise sort last and be taken as the latest version (e.g. "1.5.0^{}").
    ensure_git_safe_directory(script_dir)
    full_cmd = "/usr/bin/git -C {} ls-remote --tags --refs origin | awk -F'/' '{{print $3}}' | sort -V | tail -n 1".format(script_dir)
    try:
        proc = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = proc.communicate()
        result = out.decode("utf-8")
        if proc.returncode != 0:
            print("Error checking remote version: {}".format(err.decode("utf-8").strip()))
            return config.version
    except Exception as e:
        print("Error: {}".format(e))
        return config.version

    latest_tag = result.strip()
    # On any failure fall back to the installed version so HA never shows a
    # phantom "update available" pointing at a bogus version.
    return latest_tag if latest_tag else config.version


def replace_file(path, text):
    """Replace path with text atomically, so a crash can't leave it truncated. Keeps its
    owner and permissions: config.py holds passwords."""
    old = os.stat(path)
    tmp = path + '.tmp'
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        f.write(text)
    if os.geteuid() == 0:
        os.chown(tmp, old.st_uid, old.st_gid)
    os.chmod(tmp, stat.S_IMODE(old.st_mode))
    os.replace(tmp, path)


def update_config_version(version, script_dir):
    config_path = os.path.join(script_dir, 'config.py')
    with open(config_path, 'r') as f:
        lines = f.readlines()

    print(":: Updating config version to {}".format(version))
    replace_file(config_path, ''.join(
        'version = "{}"\n'.format(version) if re.match(r'version\s*=', line) else line for line in lines))


def install_requirements(script_dir):
    main_dir_path = os.path.dirname(script_dir)
    requirements_path = os.path.join(main_dir_path, 'requirements.txt')
    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-q", "-r", requirements_path],
            check=True, timeout=600,
        )
        print("Requirements installed successfully.")
        return True
    except (subprocess.SubprocessError, OSError) as e:
        print(f"An error occurred while installing requirements: {e}")
        return False


def current_commit(script_dir):
    """The checked out commit, or None if git can't tell."""
    result = subprocess.run(['/usr/bin/git', '-C', script_dir, 'rev-parse', '--verify', 'HEAD'],
                            universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return result.stdout.strip() if result.returncode == 0 else None


def roll_back(script_dir, commit):
    """Return to the commit from before the update, so the installed packages and
    config.py still match the code. --keep never discards local changes."""
    if not commit or commit == current_commit(script_dir):
        return
    result = subprocess.run(['/usr/bin/git', '-C', script_dir, 'reset', '--keep', commit],
                            universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode == 0:
        print(":: Went back to the version from before the update")
    else:
        print(":: Could not go back to the previous version: {}".format(result.stderr.strip()))


def saved_changes(script_dir):
    """The newest git stash entry, or None."""
    result = subprocess.run(['/usr/bin/git', '-C', script_dir, 'rev-parse', '--verify', '--quiet', 'refs/stash'],
                            universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return result.stdout.strip() if result.returncode == 0 else None


def undo_conflict(script_dir, commit, old_stash):
    """Return to the previous commit with the local changes applied again, after they
    conflicted with the new version. git has kept them in a new stash entry then; without
    one nothing is touched, as resetting would lose them."""
    stash = saved_changes(script_dir)
    if not commit or not stash or stash == old_stash:
        print(":: Resolve the conflicts by hand in {}".format(script_dir))
        return
    for command in (['reset', '--hard', commit], ['stash', 'pop']):
        result = subprocess.run(['/usr/bin/git', '-C', script_dir] + command, universal_newlines=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode != 0:
            print(":: Could not restore the previous version, your changes are in 'git stash': {}".format(
                (result.stderr or result.stdout).strip()))
            return
    print(":: Went back to the version from before the update, with your changes")


def restore_ownership(script_dir):
    """Give files that root created in a user's checkout (git objects, packages) to that
    user, who otherwise can't update from the shell any more."""
    root = os.path.dirname(os.path.abspath(script_dir))
    if os.geteuid() != 0 or not os.path.exists(os.path.join(root, '.git')):
        return
    owner = os.stat(root)
    if owner.st_uid == 0:
        return
    for folder, subfolders, files in os.walk(root):
        for name in subfolders + files:
            path = os.path.join(folder, name)
            try:
                if os.lstat(path).st_uid == 0:
                    os.chown(path, owner.st_uid, owner.st_gid, follow_symlinks=False)
            except OSError as e:
                print("Warning: could not change the owner of {}: {}".format(path, e))


def do_update(script_dir, version=config.version, git_update=True, config_update=True,
              progress_cb=None):
    try:
        return _do_update(script_dir, version, git_update, config_update, progress_cb)
    finally:
        restore_ownership(script_dir)


def _do_update(script_dir, version, git_update, config_update, progress_cb):
    def report(pct):
        if progress_cb:
            try:
                progress_cb(pct)
            except Exception:
                pass

    print("Current version: {}".format(config.version))
    report(0)
    if git_update:
        print(":: Updating git repository", script_dir)
        ensure_git_safe_directory(script_dir)
        previous = current_commit(script_dir)
        old_stash = saved_changes(script_dir)
        try:
            # Set autostash through the config: git < 2.27 (e.g. Debian Buster) refuses
            # 'pull --autostash' without --rebase, but ignores a config it doesn't know.
            result = subprocess.run(['/usr/bin/git', '-C', script_dir, '-c', 'merge.autoStash=true',
                                     'pull', '--ff-only'],
                                    check=True, universal_newlines=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            print(result.stdout)
            # Autostash can leave conflicts while git pull itself returns success.
            conflicts = subprocess.run(
                ['/usr/bin/git', '-C', script_dir, 'diff', '--name-only', '--diff-filter=U'],
                check=True, universal_newlines=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            if conflicts.stdout.strip():
                print(":: Not updated, your local changes conflict with the new version: "
                      + ", ".join(conflicts.stdout.split("\n")[:-1]))
                undo_conflict(script_dir, previous, old_stash)
                return False
        except subprocess.CalledProcessError as e:
            # Surface the failure (visible in journalctl) instead of letting the
            # exception kill the caller thread silently, and abort the update.
            print(":: git pull failed: {}".format((e.stderr or e.stdout or str(e)).strip()))
            return False
        report(30)
        if not install_requirements(script_dir):
            roll_back(script_dir, previous)
            return False
        report(70)

    if display_config_differences(script_dir + '/config.py', script_dir + '/config.py.example') and config_update:
        print(":: Updating config.py")
        update_config(script_dir + '/config.py',script_dir + '/config.py.example')

    if version != config.version:
        update_config_version(version, script_dir)

    report(90)
    return True


if __name__ == '__main__':
    script_dir = os.path.dirname(os.path.realpath(__file__))
    sys.exit(0 if do_update(script_dir, check_git_version_remote(script_dir)) else 1)
    