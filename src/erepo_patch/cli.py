"""Command-line entry point for erepo-patch."""

import argparse


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="erepo-patch",
        description="Replay temporary patches in Gentoo Portage repositories.",
    )
    parser.parse_args(argv)
    parser.print_help()
    return 0
