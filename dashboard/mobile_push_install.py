"""Optional immutable Python environment for the mobile relay, pinned with hashes."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def find_uv():
    # launchd, systemd and ssh may leave out the folders uv installs itself to.
    folders = [os.environ.get('PATH') or os.defpath, str(Path.home()/'.local/bin'), str(Path.home()/'.cargo/bin'),
               '/opt/homebrew/bin', '/usr/local/bin']
    return shutil.which('uv', path=os.pathsep.join(folders))


def install(root, python, requirements, *, dry_run=False, run=subprocess.run):
    root, requirements = Path(root), Path(requirements)
    version = hashlib.sha256(requirements.read_bytes()).hexdigest()[:20]
    candidate = root/'deps/mobile-push'/version
    executable = candidate/'bin/python'
    if dry_run:
        print('Mobile push: prepare optional pywebpush 2.5.0 environment; no keys, subscription or delivery.')
        return
    def check():
        run([str(executable),'-c',"import pywebpush,PIL,importlib.metadata; assert importlib.metadata.version('pywebpush')=='2.5.0'"],check=True)
    candidate.parent.mkdir(parents=True, exist_ok=True)
    with open(candidate.parent/'.lock','w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        try:
            check()
        except (OSError,subprocess.SubprocessError):
            # Missing, or left half-built by a lost network. Build it from the start.
            if candidate.is_symlink():raise ValueError('mobile_push_candidate_unsafe') from None
            uv = find_uv()
            if not uv:raise ValueError('mobile_push_uv_missing') from None
            if candidate.exists():shutil.rmtree(candidate)
            run([uv,'venv','--python',str(python),str(candidate)],check=True)
            run([uv,'pip','install','--no-build','--require-hashes','--python',str(executable),'-r',str(requirements)],check=True)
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
    print('Mobile push dependencies ready. Reapply phone access to select this Python. No notification permission or subscription was created.')


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--install',required=True)
    parser.add_argument('--python',required=True)
    parser.add_argument('--requirements',required=True)
    parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args()
    try:
        install(args.install,args.python,args.requirements,dry_run=args.dry_run)
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        parser.exit(1,f'Mobile push: {exc if isinstance(exc,ValueError) else type(exc).__name__}\n')


if __name__=='__main__':main()
