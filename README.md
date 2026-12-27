# Fix for a TP-Link ER605 stuck on the backup WAN

A Home Assistant automation plus a small Python script. It fixes an ER605 that stays on its backup WAN after the main line has come back. It works unattended and has been tested on three real power cuts.

**AI disclosure:** the script and the Home Assistant config were written with AI assistance (Claude, by Anthropic). I tested them myself on my own router, on three real outages and on deliberate tests.

Full write-up: https://er605.neil-mercer.com

## The problem

My ER605 has two WAN connections: WAN1 is a cable modem (main) and the second WAN is a 4G router (backup). When the cable line drops, even briefly, the ER605 fails over to the backup correctly. Sometimes it never fails back. WAN1 shows as Connected with the same address, but nothing passes, and the online check for WAN1 stays "offline". Waiting does not help. Clicking Disconnect and then Connect on WAN1 in the router's web page fixes it at once.

For me it follows the cable modem restarting at the start of a power cut. That is a theory, not proven.

## The fix

1. Home Assistant watches the public IP address. If it is not the main provider's address for 10 minutes, it acts. (A normal failback takes about 2 minutes, so 10 minutes means it is really stuck, or the provider really is down.)
2. It runs the script. The script logs in to the ER605 web interface, presses Disconnect, then Connect on WAN1, and waits for WAN1 to get an address again.
3. It waits 3 minutes, checks the public address again and sends a notification: fixed, or try again (up to 4 tries).

## Results

Three real outages in a row, each fixed unattended on the first try. Each time it took about 12 minutes on the backup line from the moment the main line dropped (10-minute wait plus about 2 minutes to reconnect and fail back).

## What you need

- An ER605 in standalone mode (not managed by an Omada controller). Mine shows "ER605 v2.30".
- Home Assistant with a way to run a Python script (`shell_command`) and edit `configuration.yaml` and `secrets.yaml`.
- A public-IP sensor, and a way to tell which line you are on (the address range or the provider's name).

## Files

- `er605_wan1.py`: the script. Put it in your Home Assistant `/config` folder.
- `home-assistant-config.yaml`: the Home Assistant parts (shell commands, a "which line am I on" script, the automation). Paste each part where its heading says. It is not one file to load as-is.

## Setup in short

1. Put the router's admin password in `secrets.yaml` as `er605_password: "..."`.
2. Copy `er605_wan1.py` into `/config`. Add the shell_command and rest_command parts to `configuration.yaml` and restart.
3. Test with `status` first (it only reads). Then test `reconnect` once by hand while the internet is not in use.
4. Add the "main line" script and the automation. Edit the address range, your phone's notify service and the sensor name.
5. Test the whole thing by clicking Disconnect on WAN1 in the router page and waiting about 12 minutes.

## Why the login is not a one-liner

The ER605 web interface combines the password with the router's uptime and encrypts it with RSA with no padding before sending it. I found this by recording the login page with the browser's developer tools, and the script repeats the same steps. A firmware update could change it and break the script.

## Safety and warnings

- **Login lockout:** the ER605 locks logins after 9 failed attempts. The script makes one login attempt per run and never retries. After a failed login it writes a flag file and refuses to try again until you delete it.
- **One admin session at a time:** a script login logs you out of the router's web page, and logging in by hand during a script run makes the script fail. Keep the router page logged out during outages.
- **Password storage:** the router password lives in Home Assistant (`secrets.yaml`). Home Assistant backups contain it, so encrypt your backups, and avoid add-ons or integrations you do not trust.
- **Certificate:** the script does not verify the router's certificate (the ER605 uses a self-signed one). Use it only on your own local network.
- Tested on one ER605 ("v2.30") and one cable provider. No guarantee for other models or firmware. Use at your own risk.

## Caveats

- It also runs during a genuine outage at your provider. That is harmless: it does nothing useful and stops after 4 tries.
- A reconnect costs about 2 minutes on the backup line while the ER605 fails back.
- If your modem keeps changing your address, adjust the "which line am I on" test.
- The result notification goes to the phone only. On my phone, notifications sent right after the line switched back arrived 15 to 28 minutes late (probably because the phone's connection to the notification service drops when the line changes). The Home Assistant page itself is always on time.
