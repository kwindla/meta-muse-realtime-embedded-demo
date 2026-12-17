"""Exercise the local model stack with synthetic speech and no Watch."""

import unittest
from functools import partial

from loguru import logger

from pushpull.agent import Cascade, pipeline, say
from pushpull.session import Reply


class CascadeTests(unittest.IsolatedAsyncioTestCase):
    async def test_speech(self):
        logger.remove()
        pcm = await say("How long does it take to go to the moon?", 16000)
        r = Reply(partial(pipeline, Cascade()), pcm, [])
        await r.task
        self.assertFalse(r.failed.is_set())
        self.assertIn("moon", r.question.lower())
        self.assertNotIn("<think>", r.answer)
        self.assertTrue(r.answer)
        self.assertGreater(r.size, 24000)
