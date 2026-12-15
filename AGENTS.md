# Repository entry

For test or acceptance work, read [TESTING.md](TESTING.md) ([中文](TESTING-CN.md)).
Run `make test-setup` separately to prepare dependencies, then `make test` for local regression.
Keep local tests, capability observations, live-device/UAT and model acceptance as separate evidence;
record the candidate, command, exit status and untested layers. Do not turn skips or missing evidence into PASS.
