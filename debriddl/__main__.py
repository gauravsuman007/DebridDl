import logging
import os
import signal
import sys
import threading

from . import __version__
from .api import make_server
from .config import Config, ConfigError
from .engine import Engine
from .store import Store
from .providers import make_provider, override_api_url


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = Config.from_env()
    except ConfigError as e:
        logging.error("%s", e)
        return 2

    if url := os.environ.get("DEBRID_API_URL"):
        override_api_url(config.provider, url)
    config.data_dir.mkdir(parents=True, exist_ok=True)
    store = Store(config.data_dir / "debriddl.db")
    try:
        provider = make_provider(config)
    except Exception as e:
        logging.error("Could not start the %s client: %s", config.provider, e)
        return 2
    engine = Engine(config, store, provider)
    server = make_server(config, engine)
    if not config.password:
        logging.warning("QBT_PASSWORD is empty: the API accepts anyone who can reach it")
    engine.start()

    def shutdown(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    logging.info("DebridDl %s listening on port %s", __version__, server.server_address[1])
    server.serve_forever()
    engine.stop()
    return 0


sys.exit(main())
