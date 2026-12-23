# Deploying to AWS (EC2)

| | |
|---|---|
| Public URL | https://40-192-20-69.sslip.io (eval hooks under `/api/eval/...`) |
| Server | EC2 `i-087c77e39b3862a64`, region ap-south-2 (Hyderabad), Elastic IP `40.192.20.69`, Ubuntu 24.04 |
| Login | `ssh ndr-ec2` (an alias in your `~/.ssh/config`, see section 2) |
| What runs | 3 Docker containers from `compose.ec2.yml`: **caddy** (HTTPS, the only public ports 80/443) → **app** (our backend) → **postgres** (not reachable from outside) |
| Settings and secrets | `~/ndr-rescue/.env` on the server only. Never in git |

`sslip.io` is a free DNS name that points back to the IP inside it, which lets Caddy get a real HTTPS certificate without buying a domain. HTTPS matters because judges send their TMS key in the request body.

## 1. Deploy a new version (the everyday routine)

```bash
git add ... && git commit -m "..."     # only committed code is deployed
bash deploy/deploy.sh                  # Git Bash on Windows, or Terminal on macOS/Linux
```

The script:
1. stops if `backend/`, `deploy/` or `compose.ec2.yml` has uncommitted changes;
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

They need three things. None of them is the `.pem` file or the `.env`.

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

Log in with `ssh ndr-ec2`, then `cd ~/ndr-rescue`. `dc` below means `docker compose -f compose.ec2.yml`.

| Task | Command |
|---|---|
| Which version is live | `cat DEPLOYED` |
| Are the containers healthy | `dc ps` |
| Follow the app's logs | `dc logs -f app` (Ctrl+C stops following, not the app) |
| Restart the app | `dc restart app` |
| Change a setting | edit `.env` (`nano .env`), then `dc up -d` |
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
| Conversation endpoints answer 503 | `SARVAM_API_KEY` is missing in the server's `.env` |
| Logs full of 404s for `/.env`, `/config.json`, `/README.md` | Normal: bots scan every public IP within minutes. Those paths don't exist on our server |

## 5. First-time setup of a new server (already done on 23 Dec; only for a brand-new server)

1. **AWS console:** launch Ubuntu 24.04 (t3.small, 20 GB or more); allocate an **Elastic IP** and associate it; security group inbound: SSH from your IP, HTTP 80 and HTTPS 443 from Anywhere-IPv4. Never open 5432 or 8000.
2. **Key file (Windows):** `icacls <key.pem> /inheritance:r` and `icacls <key.pem> /grant:r "%USERNAME%:(R)"`; add the `Host ndr-ec2` block (section 2) with `IdentityFile` = the `.pem` path; `ssh ndr-ec2` once and answer `yes`.
3. **Docker on the server**, if missing: `sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2 && sudo usermod -aG docker ubuntu`, then log out and in. (Our instance's image already had Docker.)
4. **Server settings:** create `.env.ec2` in the repo root on your laptop (git-ignored):
   ```
   POSTGRES_PASSWORD=<py -c "import secrets; print(secrets.token_hex(24))">
   DOMAIN=<IP with dashes>.sslip.io
   TMS_BASE_URL=https://d2fx6o52qv8n2b.cloudfront.net
   TMS_API_KEY=<a sandbox tenant just for the server>
   SARVAM_API_KEY=<Sarvam key>
   SARVAM_MODEL=sarvam-105b
   EVAL_HOOKS_ENABLED=true
   TEST_MODE_ENABLED=false
   ```
   Copy it: `ssh ndr-ec2 "mkdir -p ~/ndr-rescue"`, `scp .env.ec2 ndr-ec2:ndr-rescue/.env`, `ssh ndr-ec2 "chmod 600 ~/ndr-rescue/.env"`.
   The password is used only when the database is first created; changing it later needs a change inside Postgres too.
5. **Deploy:** `bash deploy/deploy.sh` (section 1).

Test mode is always off on the server: `compose.ec2.yml` forces it, whatever `.env` says.
