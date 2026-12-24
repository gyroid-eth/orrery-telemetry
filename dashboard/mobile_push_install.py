"""Optional immutable Python environment for the mobile relay, pinned with hashes."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

REQUIREMENTS = Path(__file__).with_name('mobile-push-requirements.txt')
TIMEOUT = 180  # For each step. A lost network must not hold an update for long.


def find_uv():
    # launchd, systemd and ssh may leave out the folders uv installs itself to.
    folders = [os.environ.get('PATH') or os.defpath, str(Path.home()/'.local/bin'), str(Path.home()/'.cargo/bin'),
               '/opt/homebrew/bin', '/usr/local/bin']
    return shutil.which('uv', path=os.pathsep.join(folders))


def lock_path(root):
    return Path(root)/'deps/mobile-push/.lock'


@contextmanager
def preparing(root):
    """Held while the parts are put in place. The phone reads it as "getting ready"."""
    path = lock_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path,'w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def current(requirements=REQUIREMENTS):
    return hashlib.sha256(Path(requirements).read_bytes()).hexdigest()[:20]


def phone_access(root):
    try:return json.loads((Path(root)/'mobile.json').read_bytes())['access'] is True
    except (OSError,ValueError,KeyError,TypeError):return False


def install(root, python, requirements=REQUIREMENTS, *, dry_run=False, run=subprocess.run):
    if dry_run:
        print('Mobile push: prepare optional pywebpush 2.5.0 environment; no keys, subscription or delivery.')
        return
    with preparing(root):build(root, python, requirements, run=run)


def build(root, python, requirements=REQUIREMENTS, *, run=subprocess.run):
    root = Path(root)
    version = current(requirements)
    candidate = root/'deps/mobile-push'/version
    executable = candidate/'bin/python'
    def check():
        run([str(executable),'-c',"import pywebpush,PIL,importlib.metadata; assert importlib.metadata.version('pywebpush')=='2.5.0'"],check=True,timeout=TIMEOUT)
    try:
        check()
    except (OSError,subprocess.SubprocessError):
        # Missing, or left half-built by a lost network. Build it from the start.
        if candidate.is_symlink():raise ValueError('mobile_push_candidate_unsafe') from None
        uv = find_uv()
        if not uv:raise ValueError('mobile_push_uv_missing') from None
        if candidate.exists():shutil.rmtree(candidate)
        run([uv,'venv','--python',str(python),str(candidate)],check=True,timeout=TIMEOUT)
        run([uv,'pip','install','--no-build','--require-hashes','--python',str(executable),'-r',str(requirements)],check=True,timeout=TIMEOUT)
        check()
    root.mkdir(parents=True,exist_ok=True)
    target=root/'mobile-push-runtime.json'
    if target.is_symlink():raise ValueError('mobile_push_runtime_unsafe')
    fd, temporary=tempfile.mkstemp(prefix='.mobile-push-',dir=root)
    try:
        with os.fdopen(fd,'w') as stream:
            os.fchmod(stream.fileno(),0o600)
            json.dump({'version':1,'python':str(executable),'candidate':version},stream)
            stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,target)
    finally:
        if os.path.exists(temporary):os.unlink(temporary)
    print('Phone notification parts are ready. No notification permission or subscription was created.')


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--install',required=True)
    parser.add_argument('--python',required=True)
    parser.add_argument('--if-phone-access',action='store_true',help='do nothing unless Phone access is on')
    parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args()
    if args.if_phone_access and not phone_access(args.install):return
    try:
        install(args.install,args.python,dry_run=args.dry_run)
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        parser.exit(1,f'Mobile push: {exc if isinstance(exc,ValueError) else type(exc).__name__}\n')


if __name__=='__main__':main()
