# Deploying SafeFile on one EC2 instance

ClamAV and the backend run with Docker Compose, and a Cloudflare Tunnel (cloudflared, installed on
the host) publishes the backend, all on a single EC2 instance (Amazon Linux 2023, t3.medium, 20 GiB). The frontend is on Cloudflare Pages.

```
browser -> Cloudflare Pages (frontend)
        -> https://api-fyp-nana.dev-r.org -> Cloudflare -> tunnel (outbound from EC2)
                                                         -> localhost:8000 (backend) -> clamav:3310
                                                         -> S3 / DynamoDB / Cognito (IAM role)
```

The backend port is bound to 127.0.0.1 only, ClamAV publishes no port, and the security group needs no inbound rule except SSH from your own
IP while you set things up. ClamAV is never reachable from outside, so file contents
(including the plaintext of files that are about to be locked) stay on the machine.

## 1. IAM role for the instance (AWS console)

1. IAM > Policies > Create policy > JSON. Paste `iam-policy.example.json` and replace
   `ACCOUNT_ID`, `BUCKET_NAME` and `USER_POOL_ID`. Name it `SafeFileBackendPolicy`.
2. IAM > Roles > Create role > AWS service > EC2. Attach `SafeFileBackendPolicy` and the
   AWS managed policy `AmazonSSMManagedInstanceCore` (Session Manager, so SSH can be closed
   later). Name it `SafeFileEC2Role`.
3. EC2 > Instances > select the instance > Actions > Security > Modify IAM role > choose
   `SafeFileEC2Role`.
4. EC2 > Actions > Instance settings > Modify instance metadata options: set
   **Metadata response hop limit = 2** (IMDSv2 stays required). Without it, code inside a
   Docker container cannot read the role credentials.

## 2. Prepare the machine

Connect from your PC (the key file is yours, never commit it):

```powershell
icacls "$env:USERPROFILE\Downloads\safefile-key.pem" /inheritance:r /grant:r "$($env:USERNAME):R"
ssh -i "$env:USERPROFILE\Downloads\safefile-key.pem" ec2-user@<PUBLIC_IP>
```

On the instance:

```bash
sudo dnf install -y docker git
sudo systemctl enable --now docker
sudo usermod -aG docker ec2-user
sudo mkdir -p /usr/local/lib/docker/cli-plugins
sudo curl -SL https://github.com/docker/compose/releases/latest/download/docker-compose-linux-x86_64 \
  -o /usr/local/lib/docker/cli-plugins/docker-compose
sudo chmod +x /usr/local/lib/docker/cli-plugins/docker-compose

# 2 GB swap as a safety net while clamd reloads its signatures
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile swap swap defaults 0 0' | sudo tee -a /etc/fstab

exit   # log in again so the docker group applies
```

## 3. Get the code and the settings

```bash
git clone https://github.com/Nanafirzanah/fyp_nana.git
cd fyp_nana/deploy
cp backend.env.example backend.env
nano backend.env     # fill in; no AWS access keys, the IAM role is used instead
```

Set `ALLOWED_ORIGINS` and `FRONTEND_URL` in `backend.env` to the address of the frontend.

## 4. Cloudflare Tunnel (installed on the EC2 host)

Cloudflare Zero Trust > Networks > Tunnels > Create a tunnel > Cloudflared. Name it
`safefile`, choose the operating system shown for Amazon Linux (Red Hat / RPM) and run the
install commands the dashboard prints, on the instance. They end with
`sudo cloudflared service install <token>`, which starts the tunnel as a system service
that survives reboots. The token is a secret: do not put it in Git or in chat.

Under "Public hostname" add `api-fyp-nana.dev-r.org`, service type HTTP, URL
`localhost:8000`. (The hostname must be one level below your domain so the free certificate
covers it.)

## 5. Start and check

```bash
docker compose up -d --build
docker compose ps                # clamav and backend "running" / "healthy"
systemctl status cloudflared     # the tunnel service is "active (running)"
curl -s localhost:8000/health    # the backend answers on the instance itself
docker compose logs -f backend   # Ctrl-C to leave

# The backend must see the instance role (prints the role ARN):
docker compose exec backend python -c "import boto3; print(boto3.client('sts').get_caller_identity()['Arn'])"
```

From any browser: `https://api-fyp-nana.dev-r.org/health` answers `{"status": ...}`.
Then build the frontend with `VITE_API_BASE_URL=https://api-fyp-nana.dev-r.org`.

## Operating notes

- Update the code by hand: `git pull && docker compose pull backend && docker compose up -d`
  (the pipeline below does this for you).
- ClamAV keeps its signatures in the `clamav-db` volume and updates them itself.
- To save credit when the system is not needed, **Stop** the instance (not Terminate).
  Public IPv4 and the disk are still billed while it is stopped.
- Close SSH (remove the inbound rule) once Session Manager works.

## 6. Automatic deployment (GitHub Actions)

`.github/workflows/deploy.yml` runs on every push to `main` that touches `backend/`,
`clamav/`, `deploy/` or the workflow itself: it runs the backend tests, builds the backend
image, pushes it to GHCR (`ghcr.io/nanafirzanah/fyp_nana-backend`), then asks the instance
through Systems Manager to run `deploy/deploy.sh` (git pull, pull the image, restart,
wait for `/health`, roll back if it fails).
The frontend is built by Cloudflare Pages separately.

One-time setup:

1. AWS IAM > Policies > create `SafeFileDeployPolicy`: allow `ssm:SendCommand` on this
   instance and on the document `AWS-RunShellScript`, plus `ssm:GetCommandInvocation` and
   `ssm:ListCommandInvocations`.
2. IAM > Users > create `safefile-github-deploy` (no console access), attach that policy,
   then Security credentials > Create access key (use case: third-party service).
3. GitHub > Settings > Secrets and variables > Actions: **Secrets** `AWS_ACCESS_KEY_ID` and
   `AWS_SECRET_ACCESS_KEY` (paste the two values yourself, never share them), and **Variable**
   `EC2_INSTANCE_ID`.
4. After the first run, GitHub > your profile > Packages > `fyp_nana-backend` > Package
   settings > Change visibility > **Public**, so the instance can pull the image without a
   password (the image holds no secret: all settings come from `backend.env`). Then re-run
   the failed deploy job.

The key can only run commands on this one instance, but that is still control of the
machine: if it ever leaks, delete the key in IAM and create a new one. A failed test or build
never reaches the instance, and `deploy.sh` goes back to the previous image if the new one
is not healthy.

To roll back, run the workflow again from an older commit, or on the instance set the image to an
older tag (`...:<commit sha>`) in `docker-compose.yml` and `docker compose up -d`.
