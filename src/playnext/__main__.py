try:
    from .app import main
except ImportError:  # PyInstaller runs this file as a top level script
    from playnext.app import main

if __name__ == "__main__":
    main()
