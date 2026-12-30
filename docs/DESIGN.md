# Lumicore for Home Assistant — Design

**First written:** 2026-12-28
**Status:** The code of H0 to H3 is written. H0 to H2 are done: it runs in a real Home Assistant with a Dig2Go, an ESP32 with
60 LEDs (2026-12-28). Not tried there: a restart or an update of the device, a full `/ws`, and switching a manual relay.
**Goal:** Lumicore LED controllers in Home Assistant, found by themselves, with lights, effects, presets and relays
that work like those of any other light. No cloud, no token, no YAML.

The firmware is in `andyshinn/lumicore`. Its `docs/DESIGN.md` is the source of truth for device behaviour; "FW §n" refers to
that file. The HTTP API is in `api/` of `lumicore-spec`: file names such as `api/presets.md` are from there. "HA" is Home Assistant.

Claims marked **(unverified)** are assumptions that a milestone must confirm.

---

## 1. Decisions

All were agreed with the user on 2026-12-28.

| # | Decision | Rationale |
|---|---|---|
| D1 | **A custom integration, not an app.** Installed from HA's Marketplace, which was HACS until HA 2026.11. | Devices and entities come from integrations. Apps (once "add-ons") are programs next to HA, and need HA OS. |
| D2 | **A public GitHub repository from the start.** The user tries it first, as a custom repository; the catalogue comes later. | The Marketplace installs only from public repositories. |
| D3 | **No token in the first version.** So no firmware install, restart, device config or script upload. | Light, presets and relays are open (FW D10). The firmware has pairing since (`api/pairing.md`), so a later version can get the token with a press of the button. |
| D4 | **Live over `/ws`**, with HTTP for changes and lists. | Changes from the app or CLI show within a moment. |
| D5 | **The device light always exists.** With one segment it has everything. With several it keeps power and overall brightness, and each segment gets a light. | An automation for on/off and brightness survives a new layout. |
| D6 | **The firmware gets power and brightness for each segment**, and the design assumes them. | Otherwise a segment cannot be a light (§8). |
| D7 | **Choosing a colour selects the effect Solid** and sets its colour. | It is the only built-in effect with a colour. |
| D8 | **Presets are scenes.** | The firmware does not remember which preset is active (`api/presets.md`), and a scene has no state either. |
| D9 | **Palettes are selects, manual relays are switches.** | |
| D10 | **Effect parameters are set with an action**, not with entities. | They change with the effect, so most entities would be unavailable most of the time. |
| D11 | **Telemetry sensors are off by default** and written less often than they arrive. | Telemetry comes every 2 s, which would fill HA's database. |
| D12 | **The device client is a module in this repository** without any import from HA. It becomes a PyPI package only for a move into HA itself. | One release per change. HA core requires a library on PyPI. |
| D13 | **Turning on a segment while the device is off lights only that segment** (§4.3). | Otherwise the whole strip lights up for one segment. |
| D14 | **A preset also turns the device on.** | A scene that shows nothing looks broken. The firmware itself leaves power alone, and every client does this (`api/presets.md`). |
| D15 | **Oldest HA: 2026.11.** | The first with the Marketplace, and there are no users of older ones to keep. |
| D16 | **No code for older firmware.** A device without the fields of §8 is refused, with a message that says to update it. | There is no firmware release yet, so nobody has an older one. |
| D17 | **MIT licence, domain `lumicore`.** | Same as the firmware and the CLI. No integration in HA or in the default list of HACS has this domain (2026-12-28). |

### 1.1 Not in the first version

- With the token, from pairing: firmware updates (`update` entity), restart, reauthentication.
- Identify: the firmware cannot do it over HTTP yet (§8).
- Editing segment layouts, saving presets, palettes and scripts. The app and the CLI do that.
- Entities for effect parameters, and a dashboard card.
- Keeping several devices in step. HA's light groups send one request to each.

---

## 2. What the user sees

One HA device for each Lumicore device, with its name, chip and firmware version.

| Entity | When | Unique ID | Default |
|---|---|---|---|
| `light` device | Always | `<id>` | On |
| `light` segment | For each segment, if there are several | `<id>_segment_<n>` | On |
| `select` palette | For each segment | `<id>_segment_<n>_palette` | On |
| `scene` preset | For each preset | `<id>_preset_<name>` | On |
| `switch` relay | For each relay in `manual` mode | `<id>_relay_<n>` | On |
| `binary_sensor` effect problem | Always, diagnostic | `<id>_effect_problem` | On |
| `binary_sensor` power limit active | Always, diagnostic | `<id>_power_limited` | Off |
| `sensor` estimated current, frame rate, free memory, last restart | Always, diagnostic | `<id>_<key>` | Off |

- `<id>` is the factory MAC (`api/discovery.md`), so entities stay when the device is renamed or gets another address.
- **Names.** The device light has the name of the device. A segment has its own name from the firmware, or "Segment 0" for index 0 if that is empty (`product/terms.md` in `lumicore-spec`). *(Decided on 2026-12-29. The code still counts from 1.)*
- **Relays that follow the light** have no entity: the light is their switch. `light` or `manual` is in `mode` of `GET /relays`.
- **Effect problem** is on while a segment has an `error`. The attribute `errors` has the name of each such segment and the text, because a failed script only looks like a dark strip.
- **The select** is called "Palette" with one segment, and "Left palette" or "Segment 2 palette" with several. Names follow those of the device without a reload.

### 2.1 Entities that come and go

Presets, segments and relays can change at any time, also from the app.

- **New ones appear at once**, without a reload.
- **A deleted preset** is removed from HA. A renamed one is a new scene, because the name is its identity (`api/presets.md`).
- **A segment that is gone** stays, but is unavailable. A preset can change the layout, so it may be back in an hour, and
  removing the entity would lose its area and name in HA. After a reload the user can delete it by hand.
- **Back to one segment**, all segment lights are unavailable, also the first: the device light is the light of that segment again.
- **A relay that is gone, or follows the light now**, is like a segment that is gone: its switch is unavailable, and after a reload the user can delete it.
- **From one segment to several**, the colour and effects move from the device light to the new segment lights.
  An automation that sets a colour or an effect on the device light then has to name a segment. The documentation says so.

---

## 3. Setup

- **Discovery.** The manifest asks for `_lumicore._tcp.local.`. `id` from the TXT records is the unique ID of the config entry. The user confirms, and
  nothing else is asked.
- **Only after a restart of HA.** HA reads what to look for once at its start, and the Marketplace installs without a restart. So the README asks for one.
- **By address**, for networks without mDNS. The `id` comes from `GET /info`. A known device gets the address that was entered.
- **Before an address is stored**, `GET /info` must answer with the same `id`, because anybody can announce anything over mDNS, and `GET /segments` and `GET /effects` must have what §8 asks for.
  If `api` in the TXT records is missing or not `/api/v1`, a warning says so, and the device is still tried (`api/discovery.md`). *(Decided on 2026-12-29. The code still refuses it.)*
- **A new address** that mDNS announces for a known `id` is checked the same way, then stored, and the entry reloads.
- **Reconfigure** changes the address by hand. A device with another `id` is refused.
- **One entry per device.** The entry has host, port and `id`, and no secrets.

---

## 4. Lights

Colour mode is `rgb`. Transitions and effects are supported.

### 4.1 State

| HA | Device light, one segment | Device light, several | Segment light |
|---|---|---|---|
| On | The device and the segment are on, and neither brightness is 0 | The device is on, its brightness is not 0, and at least one segment is on with a brightness that is not 0 | The device and the segment are on, and neither brightness is 0 |
| Brightness | Of the device | Of the device | Of the segment |
| Effect list | All effects | None | All effects |
| Colour mode while on | `rgb` with Solid, otherwise `brightness` | `brightness` | `rgb` with Solid, otherwise `brightness` |

- **Several segments:** the device light supports only `brightness`, without a colour or effects.
- **Colour mode during an effect.** HA allows `brightness` for a light with colours while an effect runs, and also `rgb`. So Solid can be in the effect list like any other.
- **Effect names** are those of the catalogue. If two effects have the same name, both get their slug: "Fire (my-fire)" (`names.py`).
  So does one whose name is the slug of another effect, because actions take both, and one that is called "off", because HA uses that word for no effect, and then does not accept the colour mode `brightness`.
- **A live script** (FW §5.9) has no slug. The light shows "Live script" as its effect, which is not in the list. Without an effect HA would refuse the state, as above.
  A scene of HA can bring it back while the script still runs, which changes no effect. Later it is an effect that does not exist.
  An effect that has this name gets its slug.
- **White in the colour** of Solid (`#rrggbbww`) is added to all three colours as light, like Solid itself does. A colour from HA has none.
- **RGBW strips** are `rgb` too. Scripts draw RGB, and the firmware moves the common part to white (FW §4.4).
- **Colour temperature** works in actions and voice commands: HA turns it into a colour for lights without that mode. The dialog of the light shows no slider for it.
- **With one segment**, its own brightness is not visible in HA, and one that is not 255 makes the strip darker than HA says. The app shows it.

### 4.2 Turning on and changing

Without other segments to care for (§4.3), `turn_on` becomes at most two requests: `PATCH /segments/{n}` for effect, colour and the values of the segment, then `PATCH /state` for those of the device.
A request that would change nothing is left out, but one is always sent.
In this order a dark strip never shows its old effect first.

- **A colour** sends `{"effect": "solid", "params": {"color": "#rrggbb"}}`. If Solid runs already, its taper stays, because selecting the current effect only applies the values (FW §3.9).
- **An effect** sends only the effect, which starts with its defaults.
- **Both in one call:** the effect counts, and the colour only if that effect is Solid.
- **Neither:** the strip comes back as it was.
- **On while the brightness is 0:** without a brightness in the call, the last one above 0 is sent, or 128 if HA knows none (`last_brightness` of the coordinator). The same goes for a preset (D14), and for the brightness of a segment, which the lights remember.
- **Transition:** seconds become `transition_ms`, at most 60000. Without one the field is missing, so the settings of the device apply (FW §5.6).
- **The answer to a request is the new state** in HA, without waiting for `/ws`. It is what `GET` would say.

`turn_off` sends `on: false`, for the device or the segment. It never changes the brightness.

### 4.3 Device and segments together

- **Off** means dark here, for the device and for a segment: `on` is `false`, or the brightness is 0.
- **The device light turns on** and all segments are off: they are all turned on, or nothing would light up.
- **A segment turns on** while the device is off: first the others are turned off, then this one is turned on, then the device. Two segments that are turned on in one action both light up, because requests of
  one device wait for each other, and at the second one the device is on already.
  The others go off with `transition_ms` 0. Otherwise, shortly after the device was turned off, they would still be fading out when it comes on.
  The price: which segments were on before is forgotten. With 8 segments these are 9 requests, or fewer if some are off already.
- **If one of these requests fails**, the action ends there with an error. The device is turned on last, so until then nothing lights up that should not. What was changed stays, and HA shows it.
- **The last segment turns off:** the device stays on in the firmware, but its light shows off (§4.1). Relays that follow the light switch off then too, like for a device that is off.

---

## 5. The other entities

**Palette.** The select sets the first parameter of type `Palette` in the schema of the running effect, and is unavailable if there is none, as with Solid. Options are the names of
the palettes, with the slug behind a name that exists twice, or that is "unknown" or "unavailable", which HA uses for states. The schema comes from `GET /effects/{slug}`, only for effects that run, and is kept by the `hash` of the script.
Reading it needs much memory on the device (FW §3.9), so never for the whole list.
A palette that is not in the list, such as a deleted one, shows as unknown, and another one can be chosen. Choosing one does not turn anything on.

**Presets.** `scene.turn_on` calls `POST /presets/{name}/apply`, with the transition if there is one, then turns the device on if it is off (D14). The answer has the new segments.
A damaged preset, with `segments` null, is unavailable.

**Relays.** The switch shows `target`, the requested state, and not `on`: during a delay of up to 60 s it would otherwise jump back.

**Telemetry.** Values are written at most every 30 s, also whether the power limit is active. Only two things are written at once: whether the device answers, and whether there is telemetry.
Without telemetry the values are unknown. The last restart is a time, computed from `uptime_s` when telemetry arrives, and only changes if it moves by more than a minute.

### 5.1 Action `lumicore.set_effect`

For effect parameters in automations. The target is a light of this integration.

```yaml
action: lumicore.set_effect
target:
  entity_id: light.shelf
data:
  effect: flow
  params:
    speed: 60
    palette: ocean
  transition: 3
```

- `effect` is a name or a slug. Without it, `params` are for the effect that runs, and all others keep their values.
- The light is turned on, as with `turn_on`.
- The device checks the values. Its message, such as the one for `params.speed`, is the error in HA.
- With several segments the device light is refused, with a message that says to choose a segment.
- One of `effect` and `params` is needed.

---

## 6. Connection

The device is small: one server task, few sockets, 4 places for `/ws`. HA takes one of them for good.

**Start.** `GET /info` checks the `id`. Then `/ws` connects, and brings state, segments and relays by itself. Then `/config` (for the device name, and it is open to read),
`/effects`, `/palettes` and `/presets`, one after the other, and the schemas of the effects that run. After a lost connection all of it happens again. If something fails, Solid is missing (§8), or the state is not complete after 30 s, the attempt has failed.

**While connected**, each message replaces its part of the state. `changed` reads that list again. Unknown types, fields and paths are ignored (`api/live-state.md`).
A known message that is wrong ends the connection with an error, because a part of the state would be missing.
Messages are taken soon, and long work is done elsewhere: the client answers pings only while it waits for the next message, and the device drops who does not answer for 10 s.

- **A new layout** shows when all of its new segments have arrived, and 0.2 s after their number, because segments that stay can have other values too. Unchanged ones are not sent, so nothing says that all have come.
- **Older messages.** One that was sent before a change can arrive after the answer to it. So during a request and for 0.5 s after it, messages about state, segments and relays wait, and then the last one of each counts:
  the device sends every change within 0.2 s, also those of others. If nothing at all has arrived in that time, the answer stays until the next message, at most 2 s later with telemetry.
  Then `/ws` counts, not the answer: when somebody undoes a change at once, the device sends nothing, because its last message is true again.
  One case is left: if the device has no memory for the message of a segment for more than 0.5 s, but for others, the old state of the segments shows until it comes. Power, brightness and relays go on.
- **A refresh** that somebody asks for reads everything with requests. What `/ws` brings, or is read because of `changed`, in the meantime counts more.
- **Schemas** are read at the first use of an effect, and again only if its `hash` changes. The segment shows its new effect together with the schema, or the palette would be unavailable for a moment.
  An effect that is not in the list yet waits for the `changed` that brings the list.
- **A list or a schema that the device could not send** is tried again after 30 s, and the old list stays until then. A schema that is refused for another reason than a busy device waits for a new `hash` or connection.
- **Telemetry** alone does not make entities write their state, except for those that show it (`_shows_telemetry` in `entity.py`).

**Requests** go one at a time per device, with these rules:

| Case | What happens |
|---|---|
| 503 `busy` or `out_of_memory` | Nothing has changed. Tried again up to 3 times, with growing pauses |
| The connection breaks during a change | Not repeated: it may have been made. An error in HA, and `/ws` shows what is true |
| The connection is lost, or another device answers, before a change is sent. An action can wait for that long | Not sent, an error in HA: another device can have the address by now |
| Another error of the device | An error in HA with the message of the device |
| A redirect | Refused |
| A list that breaks off | An error, never a shorter list |
| No complete answer after 15 s, or more than 1 MB | An error. Connecting has 5 s |

**Losing it.** Telemetry comes every 2 s, so 10 s of silence mean that the connection is gone, and it is made again.

- All entities are unavailable until it is back. HA's log has one line when it goes and one when it returns.
- New attempts wait 1 s, then twice as long each time, up to 30 s. After a connection that lasted a minute it starts with 1 s again.
- mDNS announcing the device starts one at once. HA passes on only what was not in its cache any more, about 2 minutes after the device went (unverified). Before that the next attempt finds it.
- A firmware update looks the same: the device is silent for about half a minute, then restarts.

**No place on `/ws`** (close code 1013): HA polls `/info`, to check the `id`, and `/state`, `/segments` and `/relays` every 10 s, and tries `/ws` again each minute. Then it also reads the lists again, because nobody says when they change. Entities work, without telemetry.
A poll that fails is a lost connection.

**Security.** Everything is plain HTTP in the local network, and this version neither has nor sends a secret. Texts from the device, such as names, are shown as text only.
The diagnostics that a user can download leave out `id`, network name, addresses and hostname, and have only the kind of the last error, because its text can have an address in it.

---

## 7. Code

```
custom_components/lumicore/
  __init__.py  manifest.json  translations/en.json  icons.json  services.yaml
  config_flow.py  coordinator.py  entity.py  services.py  diagnostics.py
  light.py  select.py  scene.py  switch.py  sensor.py  binary_sensor.py
  brand/             # icon.png and icon@2x.png, from docs/brand/icon.svg by scripts/make-icons.sh. To be replaced by the icon in product/logo.md of the spec
  client/            # no import from homeassistant
tests/
  conftest.py        # a mocked client with the state of a device, for the tests of entities
  fake_device.py     # an aiohttp server with the firmware's API, for the tests of the client
scripts/dev-ha.sh    # a Home Assistant with this integration, for trying things by hand
hacs.json  README.md  LICENSE  docs/DESIGN.md
```

- **`client/`** has the only HTTP and WebSocket code. It gets HA's shared aiohttp session, uses typed dataclasses, and raises its own errors.
- **`coordinator.py`** has one `DataUpdateCoordinator` per device. It owns the connection of §6, and hands every change to the entities with `async_set_updated_data`.
  Its `data` is never changed, only replaced. Entities change the device only through its methods, while its `lock` is held for the whole action (§4.3). A refresh holds it too, so it cannot bring back an older state.
- **The base entity holds the lock** around the whole call of HA, in `async_request_call`: for `toggle` and `brightness_step`, HA looks at the state before it calls `async_turn_on`.
- **Unique IDs** are made in `entity.py` from the keys of §2.
- **Texts** are in `translations/en.json`: `strings.json` is only for integrations in HA itself.
- **The manifest** has `integration_type: device`, `iot_class: local_push`, no `requirements`, and a `version`, which custom integrations need.
- **Rules of HA** to follow from the start, though only integrations in HA itself must: the [quality scale](https://contributors.home-assistant.io/core/quality-scale/rules/) up to Gold,
  where it applies, and strict typing. It makes a later move into HA cheap.
- HA checks action data with `probatio`, and the constants for lights are in `LightServiceArgument`. Both exist since 2026.11.0.

**Tests** use HA's own `pytest-homeassistant`, whose version is that of HA, and Python 3.14. (`pytest-homeassistant-custom-component` ended in November 2026.) The fake device follows the one of the CLI (`internal/apitest`). The same requests also run against a real board, to
see that the fake is still like it, with `LUMICORE_TEST_HOST` as in the CLI (`tests/test_contract.py`). `uv run python -m tests.fake_device` runs the fake by itself, for a real HA. Boards are shared: `scripts/with-board.sh` of the firmware.

**CI:** ruff, mypy, pytest with the oldest and the newest HA, HA's `hassfest`, and the HACS check.

**Releases** are GitHub releases, not only tags, because the Marketplace takes the version from the latest one. `hacs.json` has the oldest HA version.

---

## 8. What the firmware must add

| # | Change | For | State (2026-12-28) |
|---|---|---|---|
| F1 | **Effect Solid**: slug `solid`, `color`, and `taper` and `ends` for soft edges. Even over the whole segment by default | §4 | In the local `main` of the firmware, not pushed |
| F2 | **Power and brightness of each segment**: `on` and `brightness` in the segment object, also in presets and in `/ws`. Multiplied with those of the device | §4 | In the local `main` of the firmware, not pushed. The user has judged the fades on a strip |
| F3 | **A first release** | So that others can use this | None yet. The user wants to try 0.1.0 of the integration before it (2026-12-29) |
| F4 | **Identify over HTTP**: the blink exists in the firmware, but no route starts it | A button, later | Not planned |
| F5 | **Pairing** (`POST /pair`) | Updates, restart, later | Built, on the firmware's `main`. No release yet |

F1 and F2 are needed on the board that H1 and H2 are tried with. F3 is needed before anybody but the user can use it.

---

## 9. Milestones

| # | Name | Work | Done when |
|---|---|---|---|
| H0 | Client | Repository, CI, `client/`, fake device | The same requests pass against the fake device and a real board |
| H1 | One light | Setup, connection, device light with one segment | Found by HA without typing. A change in the CLI shows in HA, and power, brightness, colour, effect and transition work from HA |
| H2 | Segments | Segment lights, palettes, presets | A preset that changes the layout changes the lights in HA, without a reload |
| H3 | The rest | Relays, action, sensors, diagnostics, README | The user has used it for a week, over restarts of HA, router and device |
| H4 | Public | Release for others, after the first one of the firmware. Later the Marketplace's catalogue | Somebody else installs it with only the README |

---

## 10. Open questions

- **What the user wants to do with it first:** voice, schedules, sensors or dashboards. It decides what gets polished in H1 to H3.
- **Segment identity.** It is the index, so after a new layout "Segment 2" can be another place on the strip. The firmware has nothing better.
- **Relay identity** is the index too. After a change of the relay list a switch can control another relay, which matters more than for a light.
