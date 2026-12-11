#!/usr/bin/env python3
"""Run one Git command with a token supplied on stdin and kept only in memory."""
import os
import subprocess
import sys
import tempfile


def main():
    token = sys.stdin.buffer.readline().rstrip(b'\n')
    if not token or len(token) > 2048 or not hasattr(os, 'memfd_create'):
        sys.exit('A GitHub token and Linux in-memory file support are required.')
    fd = os.memfd_create('home-platform-github-token', os.MFD_CLOEXEC)
    try:
        os.write(fd, token + b'\n')
        os.lseek(fd, 0, os.SEEK_SET)
        del token
        with tempfile.TemporaryDirectory(prefix='home-platform-askpass-') as directory:
            helper = os.path.join(directory, 'askpass')
            with open(helper, 'w', encoding='utf-8') as output:
                output.write('''#!/usr/bin/env bash
case "$1" in
  "Username for 'https://github.com': "*) printf '%s\\n' x-access-token ;;
  "Password for 'https://x-access-token@github.com': "*) cat "$HOME_PLATFORM_TOKEN_PATH" ;;
  *) exit 1 ;;
esac
''')
            os.chmod(helper, 0o700)
            environment = {k: v for k, v in os.environ.items()
                           if not k.startswith('GIT_TRACE') and k not in
                           ('GIT_CURL_VERBOSE', 'GIT_CONFIG_COUNT', 'GIT_CONFIG_PARAMETERS')}
            environment.update(GIT_ASKPASS=helper, GIT_TERMINAL_PROMPT='0',
                               GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                               HOME_PLATFORM_TOKEN_PATH=f'/proc/{os.getpid()}/fd/{fd}')
            return subprocess.run(['git', '-c', 'credential.helper=', *sys.argv[1:]], env=environment).returncode
    finally:
        os.close(fd)


if __name__ == '__main__':
    sys.exit(main())
