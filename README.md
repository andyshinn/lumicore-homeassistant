# Lumicore for Home Assistant

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/brand/lumicore-symbol-dark.svg">
  <img src="docs/brand/lumicore-symbol.svg" alt="" height="96" align="right">
</picture>

[Lumicore](https://github.com/andyshinn/lumicore) LED controllers in Home Assistant: power, brightness, colours, effects, palettes,
presets and relays. Everything stays in your local network, without an account or a cloud.

> [!WARNING]
> **This is a first version for trying out.** It has only run with one real device, for a few minutes. The firmware that it needs is not
> published yet: there is no release of it, and older builds are refused.
> The plan is in [docs/DESIGN.md](docs/DESIGN.md).

## What you need

- Home Assistant 2026.11 or newer.
- A Lumicore device in the same network, with firmware that has the effect Solid, and power and brightness for each segment.

## Install

The integration is not in the catalogue of the Marketplace, so you add it by its address. Home Assistant asks you to connect a GitHub
account for that.

1. Go to **Settings > Marketplace** and select **Add from link** in the upper-right corner.
2. Under **GitHub link**, enter `andyshinn/lumicore-homeassistant`, and select **Add**.
3. Open **Lumicore** in the list and select **Install**.
4. Restart Home Assistant, also if it does not ask for it. Only then it looks for Lumicore devices in the network.

## Add a device

Home Assistant finds devices by itself. Under **Settings > Devices & services**, Lumicore devices are listed as discovered: select
**Add** and confirm.

A device with firmware that is too old is not listed. If you add it by its address, Home Assistant says so.

If a device is not found, select **Add integration**, then **Lumicore**, and enter its address, such as `lumicore.local` or
`192.168.1.40`. That is needed if the device is in another network, or if mDNS is off in its settings.

When the address of a device changes, Home Assistant notices it over mDNS. Otherwise choose **Reconfigure** in the menu of the device's
entry. The entities and their history stay.

## Entities

| Entity | What it does |
|---|---|
| Light of the device | Power and brightness. With one segment also colour and effect |
| Light for each segment | If there are several: power, brightness, colour and effect of that part of the strip |
| Select **Palette** | The colours of the running effect, for each segment. Unavailable if the effect has no palette |
| Scene for each preset | Applies the preset, and turns the device on |
| Switch for each relay | Only for relays in the mode `manual`. The others follow the light |
| Binary sensor **Effect problem** | On while the script of an effect fails, which otherwise only looks like a dark strip |

These are off by default. You can enable them on the page of the device:

| Entity | What it shows |
|---|---|
| Binary sensor **Power limit active** | The device dims the strip to stay below its current limit |
| Sensor **Estimated current** | What the LEDs use, by the device's own calculation |
| Sensors **Frame rate**, **Free memory**, **Last restart** | For finding problems |

- **A colour** is the effect Solid. If you choose a colour while another effect runs, Solid replaces it.
- **Another effect** from the list starts with its default values. Choosing the one that runs already changes nothing. To set the
  values, use the action below.
- **Transitions** can take up to 60 seconds. Without one in the action, the settings of the device apply.
- **New presets, segments and relays** appear by themselves. You make them with the
  [Lumicore CLI](https://github.com/andyshinn/lumicore-cli), not in Home Assistant.

## Action `lumicore.set_effect`

It chooses an effect and sets its parameters:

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

| Field | Meaning |
|---|---|
| `effect` | Name or slug of the effect. Without it, `params` are for the effect that runs |
| `params` | Values by the keys of the parameters. With a new effect, all others get their defaults. Otherwise they keep their values |
| `transition` | Seconds |

- The light turns on, if it is off.
- If the device has several segments, choose the light of a segment, not that of the device.
- The device checks the values, and Home Assistant shows its message if one is wrong.
- `http://<address>/api/v1/effects/flow` lists the parameters of the effect `flow`.

## Automations

Replace the names of the entities by yours.

**A preset at sunset**

```yaml
alias: Shelf in the evening
triggers:
  - trigger: sun
    event: sunset
actions:
  - action: scene.turn_on
    target:
      entity_id: scene.shelf_evening
    data:
      transition: 10
```

**Dim at night, but only if the light is on**

```yaml
alias: Shelf at night
triggers:
  - trigger: time
    at: "22:30:00"
conditions:
  - condition: state
    entity_id: light.shelf
    state: "on"
actions:
  - action: light.turn_on
    target:
      entity_id: light.shelf
    data:
      brightness_pct: 15
      transition: 60
```

**Fire that burns higher when it is cold outside**

```yaml
alias: Shelf warms up
triggers:
  - trigger: numeric_state
    entity_id: sensor.outdoor_temperature
    below: 5
actions:
  - action: lumicore.set_effect
    target:
      entity_id: light.shelf
    data:
      effect: fire
      params:
        cooling: 30
        sparking: 180
```

**A message when an effect fails**

```yaml
alias: Shelf has an effect problem
triggers:
  - trigger: state
    entity_id: binary_sensor.shelf_effect_problem
    to: "on"
    for: "00:01:00"
actions:
  - action: persistent_notification.create
    data:
      title: Lumicore
      message: An effect of the shelf does not run.
```

## Known limits

**Segments**

- **From one segment to several**, colour and effects move from the light of the device to the new lights of the segments. Automations that
  set a colour or an effect on the light of the device then have to name a segment. Power and brightness go on working.
- **A segment is known by its number.** After a new layout, "Segment 2" can be another part of the strip.
- **A segment that is gone** stays in Home Assistant as unavailable, because a preset can bring it back. You can delete it after a
  reload of the integration.
- **Turning on one segment while the device is off** lights only that one. Which segments were on before is forgotten.
- **Turning on the device** when all of its segments are off turns on all of them.
- **With one segment**, a brightness that was set for the segment itself is not visible here, and makes the strip darker than shown.

**Presets and relays**

- **A preset that you rename** is a new scene, and the old one is removed. Automations need the new name.
- **A relay is known by its number.** After a change of the list of relays, a switch can control another relay. Check this before
  you use the switches again, above all if something other than LEDs is connected.

**Everything else**

- Updates of the firmware, restarts and the settings of a device are not possible from Home Assistant.
- There is no slider for the colour temperature. Actions and voice commands with one work, and become a colour.
- Several devices in a light group each get their own command, so they do not change in the same instant.
- The connection is plain HTTP without a password. Everybody in your network can control the lights, with or without Home Assistant.

## Problems

If a device is unavailable, check first that `http://<address>/api/v1/info` opens in a browser. Home Assistant tries to connect again by
itself, at least every 30 seconds.

For a [report](https://github.com/andyshinn/lumicore-homeassistant/issues), download the diagnostics from the menu of the device's entry
and attach them. Addresses, the network name and the ID of the device are left out. Names of segments and presets can be in it.

## Remove

1. Under **Settings > Devices & services > Lumicore**, delete each device from the menu of its entry. The device itself does not change.
2. In **Settings > Marketplace**, open **Lumicore**, and select **Uninstall** in the menu in the upper-right corner.

## License

[MIT](LICENSE)
