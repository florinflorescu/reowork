import argparse
import json
import logging
import threading
from pathlib import Path

from reowork.config import VIDEO_EXTENSIONS, Settings, load_settings
from reowork.pipeline import AnalysisService
from reowork.retention import DailyCleanup
from reowork.watcher import DirectoryWatcher


def main():
    parser = argparse.ArgumentParser(description="Local courtyard media analysis")
    parser.add_argument("--config", type=Path, help="YAML config (or REOWORK_CONFIG)")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Start the local UI and API")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument(
        "--host", help="Listen address (default: listen_host in config, or 127.0.0.1)"
    )
    serve.add_argument(
        "--allow-host",
        action="append",
        default=[],
        help="Allow a LAN IP or hostname, or '*' for any Host header; repeat for multiple names",
    )
    serve.add_argument("--watch", action="store_true", help="Also watch new FTP uploads")
    serve.add_argument("--gmail", action="store_true", help="Also poll the configured Gmail label")
    commands.add_parser("watch", help="Watch new local uploads without the UI")
    commands.add_parser("gmail-watch", help="Poll Gmail without the UI")
    auth = commands.add_parser("gmail-auth", help="Authorize Gmail locally in your browser")
    auth.add_argument(
        "--allow-permanent-delete",
        action="store_true",
        help="Explicitly authorize broad Gmail access needed for permanent message deletion",
    )
    analyze = commands.add_parser(
        "analyze", help="Analyze one file, or compare BEFORE AFTER images"
    )
    analyze.add_argument("source")
    analyze.add_argument("current", nargs="?")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = load_settings(args.config)
        if args.command == "gmail-auth":
            from reowork.gmail_auth import authorize

            authorize(settings, args.allow_permanent_delete)
            print("Gmail authorization saved locally. No emails were downloaded or deleted.")
            return
        settings.workspace.mkdir(parents=True, exist_ok=True)
        if args.command == "serve":
            import uvicorn

            from reowork.api.app import create_app
            from reowork.http_protocol import ClosingSafeH11Protocol

            settings = Settings.model_validate(
                {
                    **settings.model_dump(),
                    "listen_host": args.host if args.host is not None else settings.listen_host,
                    "allowed_hosts": [*settings.allowed_hosts, *args.allow_host],
                }
            )
            if "*" in settings.allowed_hosts:
                logging.warning(
                    "Host-header protection is disabled by allowed_hosts='*'. "
                    "Restrict access to trusted devices using your firewall."
                )
            if settings.listen_host not in {"localhost", "127.0.0.1", "::1"}:
                if not settings.allowed_hosts:
                    raise ValueError(
                        "LAN binding requires allowed_hosts in YAML or --allow-host with "
                        "this computer's LAN IP or hostname"
                    )
                logging.warning(
                    "LAN access is unauthenticated. Use only a trusted network; "
                    "do not expose this port to the internet."
                )
            settings.watch_enabled = settings.watch_enabled or args.watch
            settings.gmail.enabled = settings.gmail.enabled or args.gmail
            uvicorn.run(
                create_app(settings),
                host=settings.listen_host,
                port=args.port,
                http=ClosingSafeH11Protocol,
                use_colors=False,
            )
            return
        service = AnalysisService(settings)
        try:
            if args.command == "analyze":
                if args.current:
                    job = service.submit("compare", args.current, args.source)
                else:
                    kind = (
                        "video" if Path(args.source).suffix.lower() in VIDEO_EXTENSIONS else "image"
                    )
                    job = service.submit(kind, args.source)
                result = service.wait(job["id"])
                print(json.dumps(result["result"], indent=2))
            else:
                from reowork.gmail import GmailIntake

                watcher = DirectoryWatcher(settings, service) if args.command == "watch" else None
                gmail = (
                    GmailIntake(settings, service)
                    if settings.gmail.enabled or args.command == "gmail-watch"
                    else None
                )
                cleanup = DailyCleanup(service) if settings.retention_enabled else None
                if watcher:
                    watcher.start()
                    logging.info(
                        "Watching %s; startup scan includes recent pictures for each camera",
                        settings.workspace,
                    )
                if gmail:
                    gmail.start()
                    logging.info("Polling Gmail label %s", settings.gmail.label)
                if cleanup:
                    cleanup.start()
                try:
                    threading.Event().wait()
                except KeyboardInterrupt:
                    pass
                finally:
                    if cleanup:
                        cleanup.stop()
                    if gmail:
                        gmail.stop()
                    if watcher:
                        watcher.stop()
        finally:
            service.close()
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"reowork: {exc}\n")


if __name__ == "__main__":
    main()
