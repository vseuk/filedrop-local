"""FileDrop entry point, including a frozen executable smoke-test mode."""
import sys

def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("--self-test", "--gui-smoke-test"):
        from filedrop.smoke import run
        return run(sys.argv[1] == "--gui-smoke-test", sys.argv[2] if len(sys.argv)>2 else None)
    from filedrop.gui import main as gui_main
    gui_main()
    return 0

if __name__ == "__main__":
    sys.exit(main())
