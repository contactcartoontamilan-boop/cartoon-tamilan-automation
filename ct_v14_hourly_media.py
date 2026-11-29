"""Optional media stage for the hourly original-story queue.

It creates title-inspired draft media only; generated assets require review.
The existing scheduler's live publisher only publishes image posts, not Reels.
"""
from __future__ import annotations

import math
import wave
import hashlib
import json
import os
import re
import tempfile
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import requests

from ct_multimedia import generate_image, generate_video, generate_voice
from ctos.creative import render_pack
from ctos.platforms import PLATFORM_IMAGE
from ctos.qa import validate_assets
from v12_story_reader import owned_story_url


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name("." + path.name + ".tmp")