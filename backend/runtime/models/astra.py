import re

from .gpt import GPT
from .gpt_image import OPENAI_IMAGE_TOOL


class Astra(GPT):
    pattern = re.compile(r"gpt-6\.3-astra(?:-\d{4}-\d{2}-\d{2})?")
    hosted_shell = True
    image_tool = OPENAI_IMAGE_TOOL
