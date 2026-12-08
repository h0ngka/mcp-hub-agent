from __future__ import annotations

import uvicorn

from .main import create_app
from .settings import get_settings


def main() -> None:
    settings = get_settings()
    uvicorn.run(create_app(settings), host=settings.hub_host, port=settings.hub_port)


if __name__ == "__main__":
    main()
