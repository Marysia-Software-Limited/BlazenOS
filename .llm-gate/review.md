# Rules of this project for every reviewer

Object to a change that breaks one of these, and quote the rule.

1. Nothing heard in the room leaves the device. Heard transcripts, and words
   quoted from them, never enter a text that is sent to a cloud model. Only a
   local model reads them.
2. Private sources stay local: notes, voice memos, memory, the owner's
   documents, Telegram messages and chat ids. A conversation turn built on one
   is private too.
3. A change may not widen what a cloud model receives: no new source in a
   cloud prompt, no weaker filter, no longer quote, no new cloud call without
   the spend ledger.
4. Commands, speech recognition, the wake word, speech output and the nightly
   learning work without the network. A cloud path always has a local fallback.
5. No secret, token, key, address of a person, or real household sentence in
   code, tests, logs or examples. Test data is made up.
6. An existing test is never removed, weakened or skipped to make a change pass.
7. Polish and English stay in parity; Polish comes first.
8. A service does not die of a bad input or a failing file operation.
