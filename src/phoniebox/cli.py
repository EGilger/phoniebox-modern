"""``phoniebox`` command line: serve, check, simulate, backup, restore, diag.

The daemon itself is started by systemd (``phoniebox serve``). The other
subcommands are for you at the SSH prompt: they never need root.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from . import __version__


def _paths(home: str | None):
    from .paths import Paths

    return Paths.resolve(Path(home) if home else None)


def cmd_serve(args) -> int:
    from .daemon import Context, setup_logging

    paths = _paths(args.home)
    context = Context(paths, fake=args.fake)
    setup_logging(paths, context.settings.get("system.log_level", "INFO"))
    context.run(host=args.host or context.settings.get("web.host", "0.0.0.0"),
                port=args.port or int(context.settings.get("web.port", 8080)))
    return 0


def cmd_check(args) -> int:
    """Check the installation without starting anything (used by the installer)."""
    from . import diagnostics, readers

    paths = _paths(args.home)
    problems = []
    print(f"Phoniebox Modern {__version__}")
    print(f"  home:   {paths.home}")
    print(f"  app:    {paths.app_dir}")
    print(f"  config: {paths.config_dir}")

    info = diagnostics.os_info()
    print(f"  OS:     {info['os']} (codename {info['codename']})")
    print(f"  kernel: {info['kernel']} / userland {info['userland_arch']}")

    arch = diagnostics.arch_mismatch()
    if arch["mismatch"]:
        problems.append(
            f"64-bit kernel ({arch['kernel_arch']}) with 32-bit userland ({arch['userland_arch']}) "
            "or the reverse: re-flash with a matching image."
        )

    spi = readers.detect_spi()
    print(f"  SPI:    enabled={spi['enabled_in_config']} devices={spi['devices']}")
    if not spi["enabled_in_config"]:
        problems.append("SPI is not enabled in " + spi["config_file"])

    disk = diagnostics.disk()
    print(f"  disk:   {disk['root']['free_mb']} MB free on /")
    if (disk["root"]["free_mb"] or 0) < 500:
        problems.append("less than 500 MB free on /")

    from .settings import SettingsStore

    store = SettingsStore(paths.settings_file)
    problems.extend(store.problems)

    if problems:
        print("\nProblems found:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("\nAll checks passed.")
    return 0


def cmd_simulate(args) -> int:
    """Simulate a card scan against a running daemon (no hardware needed)."""
    import urllib.request

    url = args.url or "http://127.0.0.1/api/test/card"
    body = json.dumps({"uid": args.uid, "hold": args.hold}).encode()
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=10) as response:
        print(response.read().decode())
    return 0


def cmd_backup(args) -> int:
    from .backup import create_backup

    paths = _paths(args.home)
    path = create_backup(paths.config_dir, Path(args.output) if args.output else None)
    print(path)
    return 0


def cmd_restore(args) -> int:
    from .backup import restore_backup

    paths = _paths(args.home)
    summary = restore_backup(Path(args.archive), paths.config_dir, dry_run=args.dry_run)
    print(json.dumps(summary, indent=2))
    return 0


def cmd_diag(args) -> int:
    from . import diagnostics

    print(json.dumps(diagnostics.collect(None, None, __version__), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="phoniebox", description="Phoniebox Modern")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the daemon (used by systemd)")
    serve.add_argument("--fake", action="store_true", help="no hardware: fake reader and fake player")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    serve.add_argument("--home")
    serve.set_defaults(func=cmd_serve)

    check = sub.add_parser("check", help="check OS, SPI, disk and settings")
    check.add_argument("--home")
    check.set_defaults(func=cmd_check)

    simulate = sub.add_parser("simulate", help="simulate a card scan on a running box")
    simulate.add_argument("uid")
    simulate.add_argument("--hold", action="store_true", help="keep the card on the reader")
    simulate.add_argument("--url")
    simulate.set_defaults(func=cmd_simulate)

    backup_cmd = sub.add_parser("backup", help="create a backup archive")
    backup_cmd.add_argument("--output")
    backup_cmd.add_argument("--home")
    backup_cmd.set_defaults(func=cmd_backup)

    restore = sub.add_parser("restore", help="restore a backup archive")
    restore.add_argument("archive")
    restore.add_argument("--dry-run", action="store_true")
    restore.add_argument("--home")
    restore.set_defaults(func=cmd_restore)

    diag = sub.add_parser("diag", help="print a diagnostics report as JSON")
    diag.set_defaults(func=cmd_diag)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
