"""Desktop entry point for DCSD."""
from dcsd.policy import start

if __name__ == '__main__':
    raise SystemExit(start(desktop=True))
