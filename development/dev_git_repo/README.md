# Golden Config Lab Repository

This repository is the Git backend for a local Golden Config development environment. Push its content to an empty repository in your own GitHub account, then follow the [Local Dev Environment Quickstart Guide](https://docs.nautobot.com/projects/golden-config/en/latest/dev/local_dev_quickstart/).

Golden Config uses these folders:

- `backups/` - Golden Config writes one backup file per device here. The folder starts empty.
- `intended/` - Golden Config writes one intended configuration file per device here. The folder starts empty.
- `templates/` - Jinja2 templates that render the intended configuration. `nokia_srl.j2` renders the flat `set` configuration of a Nokia SR Linux lab device.
