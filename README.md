# OVYON OS Supervisor

## First private cloud solution for home automation

OVYON OS (former Hass.io) is a container-based system for managing your
OVYON OS Core installation and related applications. The system is
controlled via OVYON OS which communicates with the Supervisor. The
Supervisor provides an API to manage the installation. This includes changing
network settings or installing and updating software.

## Installation

Installation instructions can be found at https://ovyon.io/getting-started.

## Development

For small changes and bugfixes you can just follow this, but for significant changes open a RFC first.
Development instructions can be found [here][development].

## Release

Releases are done in 3 stages (channels) with this structure:

1. Pull requests are merged to the `main` branch.
2. A new build is pushed to the `dev` stage.
3. Releases are published.
4. A new build is pushed to the `beta` stage.
5. The [`stable.json`][stable] file is updated.
6. The build that was pushed to `beta` will now be pushed to `stable`.

[development]: https://developers.ovyon.io/docs/supervisor/development
[stable]: https://github.com/ovyon/version/blob/master/stable.json

[![OVYON OS - A project from the Open Home Foundation](https://www.openhomefoundation.org/badges/ovyon.png)](https://www.openhomefoundation.org/)
