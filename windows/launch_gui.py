import sys
from contextlib import ExitStack

from admx_eit.paths import install_default_files


def main() -> None:
    install_default_files()
    from admx_eit import gui

    if sys.argv[1:] == ["--smoke-test"]:
        with ExitStack() as resources:
            root = gui.create_root(resources)
            root.withdraw()
            try:
                window = gui.ExperimentWindow(root)
                window.frequencies()
                root.update_idletasks()
            finally:
                root.destroy()
    else:
        gui.main()


if __name__ == "__main__":
    main()
