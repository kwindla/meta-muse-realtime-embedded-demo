"""The Watch and EchoEar share a start barrier and stop together."""

import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch

from debate import DebateStart, run_echoear


class DebateTests(unittest.IsolatedAsyncioTestCase):
    @patch("asyncio.create_subprocess_exec")
    async def test_stop_before_watch_ready(self, launch):
        ended = asyncio.Event()
        ended.set()
        await run_echoear(DebateStart(), asyncio.Event(), ended)
        launch.assert_not_awaited()

    @patch("asyncio.create_subprocess_exec")
    async def test_both_ready_then_stop(self, launch):
        startup = DebateStart()
        connected, ended = asyncio.Event(), asyncio.Event()
        running, stopped = asyncio.Event(), asyncio.Event()

        async def wait():
            running.set()
            await stopped.wait()
            return 0

        board = launch.return_value
        board.returncode = None
        board.wait = wait
        board.terminate = stopped.set

        def spawn(*args, pass_fds, **kwargs):
            (fd,) = pass_fds
            os.write(fd, b"J")
            return board

        launch.side_effect = spawn
        connected.set()
        task = asyncio.create_task(run_echoear(startup, connected, ended))
        await asyncio.sleep(0)
        launch.assert_not_awaited()
        await asyncio.wait_for(startup.wait_for_jade(), 2)
        await asyncio.wait_for(running.wait(), 2)
        with self.assertRaises(OSError):
            os.fstat(launch.call_args.kwargs["pass_fds"][0])
        launch.assert_awaited_once()
        self.assertIn("--debate", launch.call_args.args)
        ended.set()
        await asyncio.wait_for(task, 2)
        self.assertTrue(stopped.is_set())

    @patch("asyncio.create_subprocess_exec")
    async def test_board_failure_reaches_launcher(self, launch):
        ready = asyncio.Event()
        ready.set()
        launch.return_value.returncode = 1
        launch.return_value.wait = AsyncMock(return_value=1)
        with self.assertRaisesRegex(RuntimeError, "EchoEar"):
            startup = DebateStart()
            task = asyncio.create_task(run_echoear(startup, ready, asyncio.Event()))
            with self.assertRaises(ConnectionError):
                await asyncio.wait_for(startup.wait_for_jade(), 2)
            await task
