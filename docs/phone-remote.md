# The board on your iPhone (Tailscale)

The run board normally answers only the Mac's own browser (127.0.0.1). With this set up, your iPhone opens the same
board at `https://<your-mac>.<tailnet>.ts.net`, over Tailscale, from Wi-Fi or 4G. Nothing is open to the internet:
only devices signed in to your tailnet can even reach it, and each phone must also be approved by you on the Mac.

## Set up (once)

1. Install Tailscale on the Mac (Mac App Store, "Tailscale", or https://tailscale.com/download/mac), open it and sign in.
2. Install the Tailscale app on the iPhone (App Store) and sign in with the **same** account. Turn it on.
3. On the Mac, in your own Terminal (not inside a Claude Code pane):

   ```
   ccbridge remote setup --dry-run     # shows what it will do
   ccbridge remote setup
   ```

   The board must be running: the command first checks that the port is your own board's, and changes nothing if not.
   It reads the Mac's tailnet name, saves it as config `remote_host`, runs
   `tailscale serve --bg http://127.0.0.1:8765` (the board's port) and prints a link
   `https://<mac>.<tailnet>.ts.net/#/terminal?k=...`. The part after `k=` is the board's login secret: send the link
   to yourself privately (AirDrop, Notes), never paste it anywhere public.
4. Open the link in Safari on the iPhone. The page says **"Waiting for approval, code XXXXXX"**, and the Mac shows a
   notification with the same code.
5. On the Mac: `ccbridge device list` (check the code and "iPhone Safari"), then `ccbridge device approve XXXXXX`.
   The phone opens the board within a few seconds. (Or approve on the Mac's own board: the "N device waiting" badge in the header opens Devices, with Approve and Revoke.) In Safari: Share, "Add to Home Screen".

If `remote setup` says "Serve (or HTTPS) is not enabled on your tailnet" and prints a `https://login.tailscale.com/...` link, open it on the Mac, enable Serve (or HTTPS), then run `ccbridge remote setup` again.

`ccbridge remote status` shows whether the tailscale CLI is found, the Mac's tailnet name, whether `tailscale serve`
points at the board, `remote_host`, and the devices.

## Security model

- Reachable only inside your tailnet (Tailscale Serve, not Funnel). Tailscale gives the HTTPS certificate.
- The board accepts exactly the Host in config `remote_host` (`<name>.ts.net`, with or without `:443`); empty means
  remote access is off and the board behaves exactly as before. With it set, a proxied request that pretends to be
  the Mac's own browser (a loopback Host plus Tailscale's forwarding headers) is refused.
- Every page and API over Tailscale, reading included, needs **both** the login (the secret from `term open` /
  `remote setup`) **and** a device you approved on the Mac. A phone that only knows the secret gets the waiting page
  and 403 everywhere else. Wrong secrets: after 5 in 10 minutes, logins answer 429 for a while.
- Cookies over Tailscale are `HttpOnly; Secure; SameSite=Strict`; writes still need the board's per-start token and
  the page's own Origin (`https://<name>.ts.net`), so another web site cannot act for you.
- Approval happens only on the Mac (`ccbridge device approve`, or the Mac's own board); a remote request can never
  approve or revoke a device, and a worker (a Claude Code job) cannot run approve / revoke / setup.
- The Mac's own browser is unchanged: it needs no approval.

## Revoke a phone (lost phone, or just to be safe)

```
ccbridge device list
ccbridge device revoke XXXXXX       # one phone
ccbridge device revoke --all        # every phone
```

Revoke ends that phone's logins at once; an open terminal on it closes within seconds. To also change the login
secret (every browser, the Mac's too, must log in again): `ccbridge term open --rotate`.
To turn remote access off entirely: `tailscale serve reset` and `ccbridge config remote_host=` (or remove the
key from `~/.ccbridge/config.json`).

## Troubleshooting

- **Pane cards show a blank black terminal, "Connection lost; reconnecting in 15 s"**, while the Mac's own board
  works: the board answered the WebSocket upgrade with an `HTTP/1.0 101` status line. Tailscale Serve relays that
  line as is, and iPhone Safari (WebKit) refuses a 101 below HTTP/1.1 (RFC 6455), so the socket never opens. Fixed:
  the board now answers `HTTP/1.1 101`. Restart the board server (Stop/Restart all, or `ccbridge serve`) to pick it
  up. In `~/.ccbridge/graph-server.log` the phone's `/api/term/ws` lines show 101 while the phone keeps retrying.
