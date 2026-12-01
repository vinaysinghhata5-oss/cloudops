"""Entry points.

python -m cloudops            run the Slack bot
python -m cloudops ask "..."  one question from the terminal (local testing, uses your kubeconfig/AWS creds)
"""

from __future__ import annotations

import asyncio
import logging
import sys

from . import agent, slack_app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("slack_bolt").setLevel(logging.WARNING)
    if len(sys.argv) >= 3 and sys.argv[1] == "ask":
        print(asyncio.run(agent.ask(" ".join(sys.argv[2:]), requester="cli")))
        return
    asyncio.run(slack_app.run())


if __name__ == "__main__":
    main()
