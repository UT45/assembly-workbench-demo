from __future__ import annotations

import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class ProjectMcpLauncherTests(unittest.IsolatedAsyncioTestCase):
    async def test_project_wrapper_starts_workbench_context(self) -> None:
        root = Path(__file__).resolve().parents[1]
        wrapper = root / "operator" / "run-workbench-mcp.sh"
        server = StdioServerParameters(command="sh", args=[str(wrapper)])
        async with stdio_client(server) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools = await session.list_tools()
        names = {tool.name for tool in tools.tools}
        self.assertIn("bootstrap", names)
        self.assertIn("create_run", names)
        self.assertIn("get_latest_evidence_image", names)


if __name__ == "__main__":
    unittest.main()
