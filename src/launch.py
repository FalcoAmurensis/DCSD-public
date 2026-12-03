"""Browser entry point for DCSD."""
import sys

from dcsd.policy import PolicyError, runtime_directory, start

if __name__ == '__main__':
    if sys.argv[1:] == ["--check-policy"]:
        try:
            runtime_directory()
        except PolicyError as error:
            sys.exit(str(error))
        sys.exit(0)
    raise SystemExit(start())
