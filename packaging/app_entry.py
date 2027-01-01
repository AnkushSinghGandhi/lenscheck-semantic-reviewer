"""The desktop app's entry point when frozen by PyInstaller (macOS .app, Windows .exe). A frozen app has no python, so the places that start `sys.executable` (a job runs `-m lenscheck.server.jobrun`; the folder picker's fallback runs `-I -c`) land here too, and it runs them the way python would."""
import runpy
import sys

DEFAULT = ["serve", "--desktop", "--host", "127.0.0.1", "--port", "8765"]   # what the Linux menu launcher runs


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    args = [a for a in args if not a.startswith("-psn_")]        # old macOS adds a process serial number
    while args[:1] in (["-I"], ["-u"], ["-B"], ["-E"], ["-s"]):   # interpreter flags: nothing to do when frozen
        args = args[1:]
    if args[:1] == ["-m"] and len(args) > 1:
        sys.argv = [args[1], *args[2:]]
        runpy.run_module(args[1], run_name="__main__", alter_sys=True)
        return
    if args[:1] == ["-c"] and len(args) > 1:
        sys.argv = ["-c", *args[2:]]
        exec(compile(args[1], "<string>", "exec"), {"__name__": "__main__"})
        return
    from lenscheck.cli import main as cli
    sys.argv = ["lenscheck", *(args or DEFAULT)]
    cli()


if __name__ == "__main__":
    main()
