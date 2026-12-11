# #"""Step 1 of a check: read the text off the card image with PaddleOCR.

# PaddleOCR runs on this server (no internet needed after its models are
# downloaded the first time). It has one reading model per script, so we run
# the model for each language the operator ticked and keep the best reading of
# each piece of text.

# Output: the card's lines, top to bottom, and how sure the reading was (0 to 1).
# """

# import threading
# from dataclasses import dataclass

# from app import config
# from app.services.errors import CheckerError

# # Operator's choice -> PaddleOCR language code
# LANG_CODES = {"English": "en", "Kannada": "ka", "Hindi": "hi", "Tamil": "ta", "Telugu": "te"}

# _models: dict[str, object] = {}
# _lock = threading.Lock()  # PaddleOCR models must not be used by two checks at once


# @dataclass
# class TextBox:
#     """One piece of text PaddleOCR found, and where it sits on the image."""

#     text: str
#     score: float
#     x1: float
#     y1: float
#     x2: float
#     y2: float

#     @property
#     def area(self) -> float:
#         return max(0.0, self.x2 - self.x1) * max(0.0, self.y2 - self.y1)

#     @property
#     def height(self) -> float:
#         return max(1.0, self.y2 - self.y1)


# # ---------- Loading PaddleOCR ----------

# def _model(code: str):
#     """Loads the reading model for one language, once, then keeps it in memory."""
#     if code not in _models:
#         try:
#             from paddleocr import PaddleOCR
#         except ImportError:
#             raise CheckerError(
#                 "Card reading isn't installed on the server yet (PaddleOCR is missing). "
#                 "See 'Set up card reading' in the backend README.",
#                 503,
#             )
#         # The first time, this downloads the model (about 100 MB), so the first check is slow.
#         _models[code] = PaddleOCR(
#             lang=code,
#             use_doc_orientation_classify=False,
#             use_doc_unwarping=False,
#             use_textline_orientation=False,
#             # oneDNN (a CPU speed-up) crashes in some PaddlePaddle 3.x versions with
#             # "ConvertPirAttribute2RuntimeAttribute not support". Off = slightly slower, but works.
#             enable_mkldnn=False,
#         )
#     return _models[code]


# def _decode(image_bytes: bytes):
#     import cv2
#     import numpy as np

#     image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
#     if image is None:
#         raise CheckerError("This image couldn't be opened. Upload a JPG or PNG of the card.", 422)
#     return image


# def _read_with(code: str, image) -> list[TextBox]:
#     with _lock:
#         result = _model(code).predict(image)[0]
#     boxes = []
#     for text, score, box in zip(result["rec_texts"], result["rec_scores"], result["rec_boxes"]):
#         text = str(text).strip()
#         if text and float(score) >= config.OCR_MIN_SCORE:
#             x1, y1, x2, y2 = (float(v) for v in box)
#             boxes.append(TextBox(text, float(score), x1, y1, x2, y2))
#     return boxes


# # ---------- Combining and ordering what was read ----------

# def _overlap(a: TextBox, b: TextBox) -> float:
#     """How much two boxes cover the same spot (0 = not at all, 1 = one inside the other)."""
#     w = min(a.x2, b.x2) - max(a.x1, b.x1)
#     h = min(a.y2, b.y2) - max(a.y1, b.y1)
#     if w <= 0 or h <= 0:
#         return 0.0
#     return (w * h) / max(1.0, min(a.area, b.area))


# def merge_readings(readings: list[list[TextBox]]) -> list[TextBox]:
#     """When two language models read the same spot, keep the more confident reading."""
#     kept: list[TextBox] = []
#     for box in sorted((b for r in readings for b in r), key=lambda b: -b.score):
#         if all(_overlap(box, k) < 0.6 for k in kept):
#             kept.append(box)
#     return kept


# def group_lines(boxes: list[TextBox]) -> list[list[TextBox]]:
#     """Puts boxes that sit side by side into one line, lines top to bottom, words left to right."""
#     lines: list[list[TextBox]] = []
#     for box in sorted(boxes, key=lambda b: (b.y1 + b.y2) / 2):
#         middle = (box.y1 + box.y2) / 2
#         if lines:
#             last = lines[-1]
#             top = min(b.y1 for b in last)
#             bottom = max(b.y2 for b in last)
#             line_middle = (top + bottom) / 2
#             # Same line if the middles are within half a text height of each other
#             if abs(middle - line_middle) <= 0.5 * min(box.height, bottom - top):
#                 last.append(box)
#                 continue
#         lines.append([box])
#     return [sorted(line, key=lambda b: b.x1) for line in lines]


# def read_card(image_bytes: bytes, languages: list[str]) -> tuple[list[str], float]:
#     """Returns (lines, confidence). Raises CheckerError if no text could be read."""
#     image = _decode(image_bytes)
#     codes = list(dict.fromkeys(LANG_CODES[l] for l in languages))
#     boxes = merge_readings([_read_with(code, image) for code in codes])
#     lines = group_lines(boxes)
#     if not lines:
#         raise CheckerError(
#             "No text could be read from this image. Upload a clear, straight photo or scan of the card, "
#             "and check the right languages are ticked.",
#             422,
#         )
#     # Confidence: average of the pieces, longer pieces count more.
#     total = sum(len(b.text) for b in boxes)
#     confidence = sum(b.score * len(b.text) for b in boxes) / max(1, total)
#     return [" ".join(b.text for b in line) for line in lines], round(confidence, 3)
