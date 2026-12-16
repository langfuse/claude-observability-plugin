from __future__ import annotations

import hashlib

LONE_SURROGATE = "\ud83d"


def test_truncate_text_keeps_head_of_text_with_lone_surrogate(hook_module):
    text = "x" * 30 + LONE_SURROGATE + " tail"

    head, meta = hook_module.truncate_text(text, max_chars=10)

    assert head == "x" * 10
    assert meta["truncated"] is True
    assert meta["orig_len"] == len(text)
    assert len(meta["sha256"]) == 64


def test_truncate_text_hash_of_valid_text_is_plain_utf8_sha256(hook_module):
    text = "x" * 30 + "\U0001F600 tail"

    _, meta = hook_module.truncate_text(text, max_chars=10)

    assert meta["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
