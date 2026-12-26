# Deploying to AWS (EC2)

| | |
|---|---|
| Public URL | https://40-192-20-69.sslip.io (eval hooks under `/api/eval/...`) |
| Server | EC2 `i-087c77e39b3862a64`, region ap-south-2 (Hyderabad), Elastic IP `40.192.20.69`, Ubuntu 24.04 |
| Login | `ssh ndr-ec2` (an alias in your `~/.ssh/config`, see section 2) |
| What runs | 3 Docker containers from `compose.ec2.yml`: **caddy** (HTTPS, the only public ports 80/443) → **app** (our backend) → **postgres** (not reachable from outside) |
| Web pages (Phase 4) | Served by **Caddy on this server** (since 25 Dec: one link for the pages and the API, from `frontend/public`), and mirrored on **Firebase Hosting**: section 6 |
| Settings and secrets | `.env.prod` (production), separate from `.env` (development). The one in use is `~/ndr-rescue/.env.prod` on the server; whoever set it up keeps a git-ignored copy in the repo root. Never in git, never in the image |

`sslip.io` is a free DNS name that points back to the IP inside it, which lets Caddy get a real HTTPS certificate without buying a domain. HTTPS matters because judges send their TMS key in the request body.

**Why the settings aren't in the Dockerfile:** the image is the code and its libraries; anyone who gets the image could read whatever was built into it, and every settings change would need a rebuild. So Docker reads `.env.prod` when the containers start (`env_file` in `compose.ec2.yml`). Same image, different settings: that's how dev and prod stay apart.

## 1. Deploy a new version (the everyday routine)

```bash
git add ... && git commit -m "..."     # only committed code is deployed
bash deploy/deploy.sh                  # Git Bash on Windows, or Terminal on macOS/Linux
```

The script:
1. stops if `backend/`, `deploy/`, `compose.ec2.yml` or `frontend/public/` has uncommitted changes;
2. packs the current commit and copies it to the server;
3. backs up the database (kept in `~/backups` on the server);
4. replaces the code, rebuilds and restarts (database migrations run automatically on start);
5. waits until the app is healthy, then calls `https://40-192-20-69.sslip.io/health` from your machine.

It ends with `Done: commit <version> is live`. Then run the Postman loop from the README with `base` = `https://40-192-20-69.sslip.io`.

A restart interrupts a chat that is mid-turn, so deploy when nobody is testing.

**Undo a bad deploy:** deploy the previous commit.
```bash
git log --oneline -5                   # find the last good commit
git checkout <good-commit> && bash deploy/deploy.sh && git checkout main
```
If the bad version added a database migration, ask before rolling back: the database may need `alembic downgrade` first, or a restore from `~/backups`.

## 2. Deploying from another computer (a teammate)

They need three things. None of them is the `.pem` file or `.env.prod`.

1. **The code.** A clone of this repo. (There is no shared remote yet; push it to a private GitHub repo and let them clone it.)
2. **Their own SSH key on the server.** Don't share the `.pem`: a personal key can be removed later without affecting anyone else.
   - Teammate: `ssh-keygen -t ed25519 -C "their-name"` (press Enter at each question), then send you the one line in `~/.ssh/id_ed25519.pub`. It's a public key, safe to send.
   - You: `ssh ndr-ec2 "echo 'ssh-ed25519 AAAA...their line...' >> ~/.ssh/authorized_keys"`
3. **Their IP allowed for SSH.** AWS console → the instance → Security tab → security group → Edit inbound rules → Add rule: type SSH, source = their public IP + `/32` (they can find it at `https://checkip.amazonaws.com`). Remove the rule when they no longer need it.

Then on their machine, add to `~/.ssh/config`:
```
Host ndr-ec2
    HostName 40.192.20.69
    User ubuntu
    IdentityFile ~/.ssh/id_ed25519
```
`ssh ndr-ec2` should log them in, and `bash deploy/deploy.sh` works the same as for you.

To remove someone: delete their line from `~/.ssh/authorized_keys` on the server and their SSH rule in the security group.

## 3. Useful commands on the server

Log in with `ssh ndr-ec2`, then `cd ~/ndr-rescue`. `dc` below is a shortcut (set up by the deploy script) for `docker compose -f compose.ec2.yml --env-file .env.prod`.

| Task | Command |
|---|---|
| Which version is live | `cat DEPLOYED` |
| Are the containers healthy | `dc ps` |
| Follow the app's logs | `dc logs -f app` (Ctrl+C stops following, not the app) |
| Restart the app | `dc restart app` |
| Change a setting | edit `.env.prod` (`nano .env.prod`), then `dc up -d`. Make the same change in your laptop copy |
| Database shell | `dc exec postgres psql -U ndr ndr` |
| Disk space | `df -h /` |

- **Never run `dc down -v`.** The `-v` deletes the database.
- Backups contain conversations and the TMS keys judges sent us. Leave them on the server.
- Stopping the instance in the AWS console is fine; the containers start again by themselves when it boots. The Elastic IP keeps the address the same.

## 4. If something breaks

| Symptom | Fix |
|---|---|
| `ssh` hangs, then times out | Your IP changed. AWS console → security group → SSH rule → source "My IP" → Save |
| `UNPROTECTED PRIVATE KEY FILE` (Windows) | `icacls <key> /inheritance:r` then `icacls <key> /grant:r "%USERNAME%:(R)"` |
| `Uncommitted changes` from the script | Commit (or `git stash`) first |
| Script says the app is not healthy | It prints the app's last log lines; the error is usually at the end |
| `/health` doesn't answer over HTTPS | `dc logs --tail 50 caddy` on the server. Ports 80 and 443 must be open to Anywhere in the security group |
| Conversation endpoints answer 503 | `SARVAM_API_KEY` is missing in the server's `.env.prod` |
| Logs full of 404s for `/.env`, `/config.json`, `/README.md` | Normal: bots scan every public IP within minutes. Those paths don't exist on our server |

## 5. First-time setup of a new server (already done on 23 Dec; only for a brand-new server)

1. **AWS console:** launch Ubuntu 24.04 (t3.small, 20 GB or more); allocate an **Elastic IP** and associate it; security group inbound: SSH from your IP, HTTP 80 and HTTPS 443 from Anywhere-IPv4. Never open 5432 or 8000.
2. **Key file (Windows):** `icacls <key.pem> /inheritance:r` and `icacls <key.pem> /grant:r "%USERNAME%:(R)"`; add the `Host ndr-ec2` block (section 2) with `IdentityFile` = the `.pem` path; `ssh ndr-ec2` once and answer `yes`.
3. **Docker on the server**, if missing: `sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2 && sudo usermod -aG docker ubuntu`, then log out and in. (Our instance's image already had Docker.)
4. **Server settings:** copy `.env.prod.example` to `.env.prod` in the repo root (git-ignored) and fill it in. Then:
   ```bash
   ssh ndr-ec2 "mkdir -p ~/ndr-rescue"
   scp .env.prod ndr-ec2:ndr-rescue/.env.prod
   ssh ndr-ec2 "chmod 600 ~/ndr-rescue/.env.prod"
   ```
   The database password is used only when the database is first created. **Don't make a new one for a server that already has a database**: the app would lose access to it.
5. **Deploy:** `bash deploy/deploy.sh` (section 1).

Test mode is always off on the server: `compose.ec2.yml` forces it, whatever `.env.prod` says.

## 6. The web pages on Firebase Hosting (Phase 4)

The customer chat and the desk console are static files in `frontend/public/`. Firebase Hosting serves them and they call the API on this server (`frontend/public/js/config.js`). A release has two halves: **the API on EC2 first** (the pages need its routes), **then the pages on Firebase**.

### 6.1 First time only

1. **Firebase CLI** (Node 22 is installed): `npm install -g firebase-tools`, then `firebase login` (it opens the browser; use the Google account that should own the site).
2. **The project:** https://console.firebase.google.com → *Create a project* → a name such as `ndr-rescue` → Google Analytics off. Note the **project ID** it shows (e.g. `ndr-rescue-1a2b3`). It can't be changed later, and it becomes the address: `https://<project-id>.web.app`.
3. **Point the folder at it:** in `frontend/`, copy `.firebaserc.example` to `.firebaserc` and replace `your-firebase-project-id` with the ID. `.firebaserc` is git-ignored.
4. **Turn Phase 4 on in the server's settings.** `ssh ndr-ec2`, `cd ~/ndr-rescue`, `nano .env.prod`, add:
   ```
   CHAT_ENABLED=true
   DESK_ENABLED=true
   DESK_PASSWORD=<a new password for the desk, not the dev one>
   DESK_TOKEN_SECRET=<a long random string>
   DEMO_NDR_ENABLED=true
   CORS_ORIGINS=https://<project-id>.web.app,https://<project-id>.firebaseapp.com,https://<DOMAIN>
   ```
   Make each secret on your laptop with `backend/.venv/Scripts/python -c "import secrets; print(secrets.token_urlsafe(24))"`. Put the same lines in your laptop copy of `.env.prod`.
   - No `CORS_ORIGINS` (or a typo in it): the browser blocks every call from the pages and the live connection is refused.
   - The server's own `https://<DOMAIN>` must be in the list too: Caddy serves the same pages there, and without it the live connection gets a 403 and the pages fall back to polling (found 26 Dec).
   - No `DESK_PASSWORD`: the desk routes don't exist (sign-in answers 404).
   - The next `bash deploy/deploy.sh` restarts the app with these settings. Without a deploy: `dc up -d`.

### 6.2 Every release

```bash
git add ... && git commit -m "..."          # only committed code goes to EC2
bash deploy/deploy.sh                       # 1. the API (migrations, e.g. 0006 for Phase 4, run by themselves)
cd frontend && firebase deploy --only hosting   # 2. the pages
```

Firebase ends with `Hosting URL: https://<project-id>.web.app`. It uploads whatever is in `frontend/public` on disk, committed or not, so commit first to keep the site and git in step.

### 6.3 Check it (two minutes, after every release)

| Step | Expect |
|---|---|
| `https://<project-id>.web.app/desk`, sign in with any name + the server's `DESK_PASSWORD` | The console; the dot top right says **live** |
| **+ Test NDR** (plays the courier on our sandbox tenant) | AWB, last 4 digits and an *Open the customer chat* link |
| Open that link, enter the last 4 digits | The opener; the conversation appears on the desk at once |
| Write a reply such as "tomorrow evening" | The bot's read-back (needs Sarvam credits) |
| Browser console (F12) | No CORS or Content-Security-Policy errors |

### 6.4 If something breaks

| Symptom | Fix |
|---|---|
| Sign-in can't reach the server; the browser console shows a CORS error | `CORS_ORIGINS` in the server's `.env.prod` must list both Firebase addresses exactly (`https://`, no `/` at the end); then `dc up -d` |
| Sign-in answers 404 | `DESK_ENABLED` or `DESK_PASSWORD` missing on the server, or the server runs code from before Phase 4 (`cat DEPLOYED`) |
| The dot never says **live** (the page falls back to polling) | The WebSocket was refused: the same origin list. Caddy passes WebSockets through as they are |
| A Content-Security-Policy error naming another address | The API address changed: update `connect-src` in `frontend/firebase.json` and the address in `js/config.js` |
| The bot answers with the holding message only | Sarvam has no credits, or `SARVAM_API_KEY` is wrong on the server |
| An old page after a release | Hard refresh (Ctrl+F5) |

**Undo a bad page release:** Firebase console → Hosting → *Release history* → the previous release → *Roll back*. The API is rolled back as in section 1.
