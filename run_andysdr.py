"""Start AndySDR (used by PyInstaller and for running from source: python run_andysdr.py)."""
import sys

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--keepalive":      # the tiny crash watcher: loads nothing but the standard library
        from andysdr.keepalive import main as watch
        sys.exit(watch(sys.argv))
    from andysdr.main import main
    main()
