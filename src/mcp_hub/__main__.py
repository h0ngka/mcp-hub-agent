from __future__ import annotations

import uvicorn
from dotenv import load_dotenv

from .main import create_app
from .settings import get_settings


def main() -> None:
    load_dotenv(".env", override=False)  # servers.yaml 의 ${VAR} 치환용
    settings = get_settings()
    uvicorn.run(create_app(settings), host=settings.hub_host, port=settings.hub_port)


if __name__ == "__main__":
    main()
