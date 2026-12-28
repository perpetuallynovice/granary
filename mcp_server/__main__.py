"""Lets you start the server with `python -m mcp_server`.

Python runs this file when a folder is started with `-m`. It only hands over to
`server.main`, and exits with the number `main` returns (0 means all is well).
"""

import sys

from mcp_server import server

sys.exit(server.main())
