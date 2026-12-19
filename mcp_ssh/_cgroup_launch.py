"""Internal trusted launcher; never exposed as a tool."""
import os
import sys

def main():
    if len(sys.argv) < 3:
        raise SystemExit(125)
    with open(sys.argv[1], "w") as stream:
        stream.write(str(os.getpid()))
    os.execv(sys.argv[2], sys.argv[2:])

if __name__ == "__main__":
    main()
