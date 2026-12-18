import multiprocessing

from cleanname.app import main

if __name__ == "__main__":
    multiprocessing.freeze_support()  # parse pool children (spawn) must not start the GUI again
    raise SystemExit(main())
