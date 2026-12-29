# CLAUDE.md

A Home Assistant integration for Lumicore LED controllers.

`docs/DESIGN.md` is the source of truth for entities, behaviour and milestones. Read the sections you touch, and
update it when a decision changes. The API of the device is the contract in `../lumicore-spec`: pages in `api/`, shapes in
`api/openapi.yaml`. Its `README.md` says how to propose a change. The firmware is in `andyshinn/lumicore`, and `components/lc_http/src/http_api.cpp`
is the code behind the API. This integration uses `on` and `brightness` of segments, which are still a proposal: branch `segment-power` of the spec.

## Commands

```bash
uv sync                    # Python 3.14, Home Assistant and the tools
uv run pytest              # some tests: uv run pytest tests/test_init.py -k retry
uv run mypy                # strict, also for the tests
uv run ruff check && uv run ruff format --check
scripts/dev-ha.sh          # Home Assistant with this integration, to try things by hand
scripts/make-icons.sh      # after a change of docs/brand/icon.svg
```

CI runs the checks too, the tests also with the oldest Home Assistant that is supported, and `hassfest` and HACS.

`scripts/dev-ha.sh` listens on http://127.0.0.1:8124 (`LUMICORE_HA_PORT`), user and password `dev`, until Ctrl+C. What you set up stays in `.dev-ha`,
which git ignores; `--fresh` starts over. It finds real devices in the network. For one that is not real, run
`uv run python -m tests.fake_device` and add its address. It has an own Python environment in there, so what Home Assistant installs does not touch `.venv`.

## Layout

- `custom_components/lumicore/client/`: the only code that speaks to a device. It never imports `homeassistant`
- `custom_components/lumicore/coordinator.py`: the state of a device, and the only way for entities to change it. Its `lock` is held for each action: `entity.py` does that for entities
- `custom_components/lumicore/entity.py`: base classes, with the unique IDs
- `custom_components/lumicore/translations/en.json`: all texts. There is no `strings.json`
- `tests/conftest.py`: a mocked client with the state of a device

## Rules

- Home Assistant changes fast. Look at the installed one in `.venv`, and at integrations in it such as `wled`, instead of relying on memory.
- The device is small. One request at a time, and never read the parameters of effects that do not run.
- Test boards are shared: use `scripts/with-board.sh` of the firmware, and brightness at 40 or lower.
