import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import threading


def setup_logging(app_dir: Path, level: int = logging.INFO) -> logging.Logger:
    """
    Configures application-wide rotating file logging under <app_dir>/logs/astrologbook.log
    and installs global exception hooks for uncaught main/thread errors.
    """
    logs_dir = app_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "astrologbook.log"

    root_logger = logging.getLogger("astrologbook")
    if root_logger.handlers:
        return root_logger

    root_logger.setLevel(level)
    root_logger.propagate = False

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        filename=str(log_file),
        maxBytes=2 * 1024 * 1024,  # 2 MB per file
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    # Also log to stdout when running in dev mode with a console attached
    if sys.stdout is not None and not getattr(sys, "frozen", False):
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        root_logger.addHandler(console_handler)

    # Route noisy third-party loggers cleanly
    for noisy in ("uvicorn.access", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    def _handle_uncaught_exception(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        root_logger.critical(
            "Uncaught main-thread exception",
            exc_info=(exc_type, exc_value, exc_tb),
        )

    def _handle_thread_exception(args: threading.ExceptHookArgs):
        if issubclass(args.exc_type, SystemExit):
            return
        thread_name = args.thread.name if args.thread else "unknown"
        root_logger.critical(
            f"Uncaught exception in background thread '{thread_name}'",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _handle_uncaught_exception
    threading.excepthook = _handle_thread_exception

    return root_logger


def get_logger(module_name: str) -> logging.Logger:
    return logging.getLogger(f"astrologbook.{module_name}")