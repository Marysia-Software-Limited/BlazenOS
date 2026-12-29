# 012 — The digest carries no heard wording to the cloud

## Today
The nightly review puts the local digest (topics, unmet requests, proposals)
into the prompt that Claude reads. The digest is made by a local model from
everything heard, and `local_digest` in
`rpi5/src/blazend/domains/ai_orchestrator/adapters/rpi5/learning/day_review.py`
passes each list through `scrub` so that no heard sentence is quoted. No test
drives that path with a local model that quotes.

## Wanted
A test with a fake local model that echoes a heard segment word for word as a
topic, as an unmet request and as a proposal, plus one short topic in its own
words: no run of three or more consecutive words of a heard segment is in the
whole prompt, and the honest topic is.

## How
New test only, in `rpi5/tests/unit/test_private_history.py`, using
`_nightly_prompt(..., transcripts=SEGMENTS, whole=True)` with a `local_chat`.
If a quoted run gets through: no source change — a strict xfail that names
which of the three lists let it pass, and say so first in the summary.

## Checks
`make test-fast` green.

## Out of scope
`scrub` itself, the digest's prompts, what the cloud prompt contains otherwise.
