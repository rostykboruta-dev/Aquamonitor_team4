"""`python -m aquamonitor`: the window without arguments, the command line with them."""
import sys


def main() -> None:
    """Open the window when no arguments are given, otherwise run the CLI command."""
    if len(sys.argv) > 1:
        from aquamonitor.cli import main as run
    else:
        from aquamonitor.ui import main as run  # tkinter is imported only for the window
    run()


if __name__ == "__main__":
    main()
