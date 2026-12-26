# Flashback camera for Home Assistant

A custom integration for Home Assistant that moves the photos of a Flashback ONE35 V2
from the camera to Home Assistant, without the app and without a cloud service. It can
also develop each photo with a film preset.

This integration is not made or supported by Flashback.

> [!IMPORTANT]
> Fetched photos are **deleted from the camera**, but only after every photo of that
> round is complete and written to disk. Photos that are on the camera cannot be fetched
> twice, so back up the folder they end up in.

## Features

- Fetches the original DNG and the camera's JPG.
- Saves a second version with a film preset: Disposable, Point & Shoot, Rangefinder,
  Monochrome or Flashback Classic.
- Shows whether the camera is ready, the photos left and the battery.
- Works with Bluetooth adapters and Bluetooth proxies.
- Does not change the firmware of the camera.

| Entity | What it does |
| --- | --- |
| **Fetch photos** (button) | Moves all photos to Home Assistant now. |
| **Automatic fetch** (switch) | Fetches by itself when there are new photos and none were taken for 5 minutes. Off by default. |
| **Preset** (select) | The film preset for new photos, or None. |
| **Status** (sensor) | Ready, Fetching photos, or Not wound or out of range. |
| **Photos left** (sensor) | Photos that still fit on the roll. |
| **Battery** (sensor) | Battery level in percent. |
| **Last fetch** (sensor) | When photos were last fetched. |

The camera only sends Bluetooth signals while it is wound. The sensors keep their last
value in between.

## Requirements

- Home Assistant 2026.12 or newer.
- A Bluetooth adapter or an active Bluetooth proxy in range of the camera.
- A 2.4 GHz WiFi network that Home Assistant can reach.

Only the ONE35 V2 with firmware 0.9.6 has been tested. The ONE35 and ONE75 are
recognized, but untested.

## Installation

### HACS

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=casdr&repository=ha-flashback&category=integration)

1. In HACS, search for **Flashback camera** and download it. If it is not listed, first
   add `https://github.com/casdr/ha-flashback` as a custom repository of the type
   Integration.
2. Restart Home Assistant.

### Manual

Copy `custom_components/flashback` into your configuration's `custom_components` folder
and restart Home Assistant.

## Configuration

1. Close the Flashback app and unplug the camera from USB.
2. Wind the camera.
3. Go to **Settings → Devices & services → Add integration → Flashback camera** and
   enter the WiFi network the camera should join.

The camera locks itself to the first app or integration that connects to it. If Home
Assistant reports that the camera is locked, press its reset button and try again.

## Where the photos go

| Folder | Contents |
| --- | --- |
| `/media/flashback/originals` | The DNG and JPG files from the camera |
| `/media/flashback/edited` | The preset versions |

Both are visible under **Media**. A photo never overwrites a different one with the same
name.

## How it works

1. Home Assistant connects over Bluetooth and tells the camera to join your WiFi.
2. It copies the photos over the local network and checks that they are complete.
3. It deletes them from the camera and turns the camera's WiFi off.
4. It develops the preset versions, one at a time.

The camera cannot take photos while its WiFi is on. If anything goes wrong before step 3,
nothing is deleted and the next round starts over.

Bluetooth is used for the connection, so the WiFi password is stored in Home Assistant
and sent to the camera. The camera's own web server uses plain HTTP without a password.

## Troubleshooting

- **Not wound or out of range**: wind the camera, close the app and unplug USB.
- **The camera did not join the WiFi**: check the network name and password, and that the
  network has 2.4 GHz.
- **Home Assistant cannot reach the camera**: allow traffic from Home Assistant to the
  camera if they are on different networks.

For other problems, download the diagnostics (**Settings → Devices & services →
Flashback camera → ⋮ → Download diagnostics**) and attach them to an issue. The WiFi
network, token and Bluetooth address are redacted.

## Credits

- The film presets are a port of [LoFi Logic](https://github.com/lofilogic/flashback-raw-editor),
  including its look tables and grain.
- The camera protocol was documented by [FlashFront](https://github.com/0ldMate/FlashFront).

## Development

See [CONTRIBUTING.md](.github/CONTRIBUTING.md).

## License

[GPL-3.0](LICENSE), like LoFi Logic.
