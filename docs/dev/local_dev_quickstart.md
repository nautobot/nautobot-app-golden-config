# Local Dev Environment Quickstart Guide

This guide gets a developer started with a local Golden Config instance that uses sample data, virtual Nokia SR Linux lab devices, and a Git repository in your own GitHub account.

By default, this guide deploys 2 Nokia SR Linux containers (`srl1` and `srl2`) next to Nautobot, then configures Nautobot and Golden Config with every object needed to back up, render, and check compliance for those devices. Finally, you run the Golden Config job that performs the backup, intended, and compliance steps against all devices.

Nokia publishes the SR Linux container image for both `amd64` and `arm64` (Apple Silicon). No account or license is required to download it.

## Prerequisites

- Docker (Docker Desktop on macOS or Windows).
- Poetry, to run the `invoke` tasks of this repository.
- A GitHub account. Golden Config pushes the device backups and intended configurations to a repository in your account.

## Setup Steps

1. Create the GitHub repository.

    Create a new **empty** repository in your GitHub account, for example `golden-config-lab`. Do not let GitHub add a README or a license. A private repository works.

    Push the seed content from `development/dev_git_repo/` to it. The seed content contains the `backups/`, `intended/`, and `templates/` folders that Golden Config uses. Replace `<your-username>` with your GitHub username.

    ```bash
    cp -r development/dev_git_repo /tmp/golden-config-lab
    cd /tmp/golden-config-lab
    git init -b main
    git add .
    git commit -m "Initial Golden Config lab content"
    git remote add origin https://github.com/<your-username>/golden-config-lab.git
    git push -u origin main
    cd -
    ```

2. Create a GitHub token.

    Golden Config needs a token to clone and push to the repository. In GitHub, open **Settings --> Developer settings --> Personal access tokens --> Fine-grained tokens** and click **Generate new token**.

    - **Repository access**: select **Only select repositories** and pick the repository you created in step 1.
    - **Permissions**: under **Repository permissions**, set **Contents** to **Read and write**.

    Copy the token. GitHub shows it only once.

3. Configure the credentials.

    Copy `development/creds.example.env` to `development/creds.env` if you have not done so already, then add the repository details to `development/creds.env`. This file is ignored by Git.

    ```bash
    LAB_GIT_URL=https://github.com/<your-username>/golden-config-lab.git
    LAB_GIT_USERNAME=<your-username>
    LAB_GIT_TOKEN=<your-token>
    ```

    Only the management command in step 6 reads these variables. It stores the URL on a standard Nautobot Git Repository and creates 2 Secrets of the `environment-variable` provider, so Nautobot's normal Git repository sync reads the username and token from the container environment.

4. Configure `invoke`.

    Copy `invoke.example.yml` to `invoke.yml` and uncomment the `compose_files` block, including the line for `docker-compose.nokia.dev.yml`. This compose file adds the SR Linux containers to the standard development environment.

5. Build and start the environment.

    ```bash
    poetry install
    invoke build
    invoke start  # or invoke debug
    ```

    Wait for Nautobot and both SR Linux containers to finish booting. On the first start, Nautobot runs its database migrations, which takes a few minutes. `invoke start` returns before the migrations are complete. Nautobot is ready when [http://localhost:8080](http://localhost:8080) shows the login page. To follow the progress, run `invoke logs --follow`.

    An SR Linux container is ready when this command prints its hostname:

    ```bash
    docker exec -u root srl1 sr_cli -d "info flat system name"
    ```

6. Populate Nautobot.

    Connect to the Nautobot container and run the management command. The `--device-count` option controls how many lab devices are created in Nautobot. It defaults to 2, which matches the number of containers started by `docker-compose.nokia.dev.yml`.

    ```bash
    invoke cli
    $ nautobot-server setup_local_dev_environment --device-count=2
    ```

    The command creates, or reuses when they already exist:

    - A location, a device role, the `Nokia` manufacturer, the `srlinux` platform and device type, and the `srl1..srlN` devices.
    - Secrets and a Secrets Group that read `LAB_GIT_USERNAME` and `LAB_GIT_TOKEN` from the environment, and the `lab` Git Repository that points at `LAB_GIT_URL`.
    - A Config Context that makes the backup job run `info flat` on SR Linux, so backups use the flat `set` format.
    - Config Remove rules that strip the hashed user password and the encrypted SNMP community strings from backups. SR Linux salts and encrypts these values per device, so they cannot be compared with the template.
    - The `DNS`, `NTP`, and `SNMP` compliance features and rules, a hier_config remediation setting, and the `Lab Settings` Golden Config setting with its dynamic group and GraphQL query.
    - Constance settings that map the `nokia_srl` network driver to the `netmiko` framework, the netutils `linux` config parser, and the hier_config `nokia_srl` driver.

7. Log in to [http://localhost:8080](http://localhost:8080) with the default `admin` / `admin` credentials.

8. Navigate to **Jobs --> Jobs** and run the Golden Config job `Execute All Golden Configuration Jobs - Multiple Device`. Do not select any filters, so the job runs against all lab devices.

    When the job finishes:

    - The `backups/` and `intended/` folders of your GitHub repository contain one `.cfg` file per device.
    - **Golden Config --> Config Compliance** shows the `DNS`, `NTP`, and `SNMP` results per device. `srl1` is non-compliant for `NTP` and `SNMP` because its startup configuration is missing lines that the template renders.
    - The detail view of a non-compliant feature shows the remediation configuration that hier_config generated.

## Lab Device Configuration

Each SR Linux container loads its startup configuration from `development/startup_configs/srl#/config.json`, which is mounted read-only at `/etc/opt/srlinux/config.json`. The configurations create the `lab` user with the password `labpass`, which matches `NAPALM_USERNAME` and `NAPALM_PASSWORD` in `development/development.env`.

The startup configurations intentionally differ from the intended configuration that `templates/nokia_srl.j2` renders:

| Device | Differences from the intended configuration |
|---|---|
| `srl1` | Missing NTP server `10.1.1.1` and the `readwrite` SNMP access group. |
| `srl2` | Missing the `readwrite` SNMP access group. |
| `srl3` | Missing NTP server `10.1.1.1`. |
| `srl4` | Fully compliant. |

Because the file is mounted read-only, `save startup` on a lab device fails. Changes made on a device are lost when its container is recreated, which keeps the lab reproducible.

To open the SR Linux CLI of a device, run `docker exec -u root -it srl1 sr_cli`.

The Nautobot container has no `ssh` client. To test the SSH connection that Golden Config uses, run `invoke cli`, then connect with Netmiko. The example command prints the hostname of the device, but you can change it as needed:

```bash
python -c "
import os
from netmiko import ConnectHandler
conn = ConnectHandler(device_type='nokia_srl', host='srl1', username=os.environ['NAPALM_USERNAME'], password=os.environ['NAPALM_PASSWORD'])
print(conn.send_command('info flat system name'))
"
```

## Adding More Devices

`docker-compose.nokia.dev.yml` defines `srl1` and `srl2`. Definitions for `srl3` and `srl4` are present but commented out, and their startup configurations already exist. To run more than 4 devices, add a service and a startup configuration for each new device, replacing `#` with the device number:

1. Add the service to `development/docker-compose.nokia.dev.yml`:

    ```yaml
      srl#:
        <<: *srlinux-common
        container_name: "srl#"
        hostname: "srl#"
        volumes:
          - "./startup_configs/srl#/config.json:/etc/opt/srlinux/config.json:ro"
    ```

2. Create the startup configuration from the template and change the `host-name` value to `srl#`:

    ```bash
    mkdir -p development/startup_configs/srl#
    cp development/startup_configs/config-template.json development/startup_configs/srl#/config.json
    ```

3. Start the new containers with `invoke start`, then run the management command again with the new total, for example `--device-count=5`. The command only adds the objects that do not exist yet.
