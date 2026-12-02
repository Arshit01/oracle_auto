# OCI Free ARM Instance Auto

Oracle Cloud's **Always Free ARM instance** (`VM.Standard.A1.Flex`, up to 2 OCPU / 12 GB RAM)
is often unavailable in popular regions such as Mumbai, Hyderabad, Frankfurt or Ashburn,
failing with **"Out of host capacity"**.

This project runs on **GitHub Actions** every 30 minutes (at :07 and :37), retries the launch about every two
minutes, and as soon as Oracle has capacity it creates the instance and **notifies you on Discord**
with the details. After success the workflow **disables itself**.

- Free: GitHub Actions minutes are unlimited for public repositories
- No PC or server has to stay on
- Safe in a public repo: no OCIDs, IPs, emails or keys are ever printed to the logs

---

## How it works

1. Checks for an instance with the same name and waits for it to become `RUNNING` before notifying.
2. Auto-detects the availability domain and public subnet. It uses the Ubuntu 26.04 Minimal aarch64 image build `2026.11.05-0` in `ap-mumbai-1` by default.
3. Tries to launch `2 OCPU/12 GB`.
4. On "out of capacity" it waits 120 s and retries; on `429 TooManyRequests` it backs off 3x longer.
5. On success it waits until the instance is `RUNNING`, sends the public IP and OCID to your
   configured Discord webhook, and disables the workflow.

---

## Setup

### 1. Get your own copy

**Fork** this repository (or copy the files into a new repository). On a fork, open the
**Actions** tab and click _"I understand my workflows, go ahead and enable them"_.

> Keep the repository **public** so Actions minutes stay free. Secrets remain encrypted and
> hidden in public repositories. For private repositories see [Private repositories](#private-repositories).

### 2. Create an OCI API key

1. OCI Console → profile icon (top right) → **My profile** → **API keys** → **Add API key**
2. Select **Generate API key pair**, click **Download private key** (`.pem`), then **Add**
3. From the _Configuration file preview_, note `user`, `fingerprint`, `tenancy` and `region`

### 3. Create a network

OCI Console → **Networking → Virtual Cloud Networks → Start VCN Wizard →
Create VCN with Internet Connectivity**. The script finds the public subnet automatically.

### 4. Create an SSH key (works on Windows PowerShell, Linux and macOS)

```bash
ssh-keygen -t rsa -b 4096 -f oci_ssh
```

- Contents of `oci_ssh.pub` → secret `SSH_PUBLIC_KEY`
- Keep `oci_ssh` (the private key) safe on your machine; you log in with it. **Never commit it.**

### 5. Create a Discord webhook

In Discord, open the channel's **Edit Channel → Integrations → Webhooks**, create a webhook,
copy its URL, and store it as the `DISCORD_WEBHOOK` repository secret.

> The webhook message includes the instance's public IP and OCID. Anyone with access to that
> Discord channel can see them.

### 6. Add the GitHub secrets

Repository → **Settings → Secrets and variables → Actions → New repository secret**

| Secret                                                         | Value                                                                 | Required  |
| -------------------------------------------------------------- | --------------------------------------------------------------------- | --------- |
| `OCI_USER_OCID`                                                | `user` from the configuration preview                                 | Yes       |
| `OCI_TENANCY_OCID`                                             | `tenancy` from the configuration preview                              | Yes       |
| `OCI_FINGERPRINT`                                              | `fingerprint` from the configuration preview                          | Yes       |
| `OCI_PRIVATE_KEY`                                              | full contents of the downloaded `.pem`, including the BEGIN/END lines | Yes       |
| `SSH_PUBLIC_KEY`                                               | contents of `oci_ssh.pub`                                             | Yes       |
| `DISCORD_WEBHOOK`                                              | Discord channel webhook URL                                           | For Discord notifications |
| `OCI_KEY_PASSPHRASE`                                           | only if your API key has a passphrase                                 | No        |
| `OCI_COMPARTMENT_OCID`                                         | defaults to the root compartment (tenancy)                            | No        |
| `OCI_SUBNET_OCID`, `OCI_AVAILABILITY_DOMAIN` | empty = auto-detect                                                   | No        |
| `OCI_IMAGE_OCID`                                               | latest Ubuntu 26.04 Minimal aarch64 in `ap-mumbai-1`                   | No        |

To find an image OCID for a specific region and shape, run this in OCI Cloud Shell. Set `COMPARTMENT_OCID` to your compartment OCID, or your tenancy OCID if using the root compartment:

```bash
COMPARTMENT_OCID="<your-compartment-or-tenancy-ocid>"
REGION="ap-mumbai-1"
oci compute image list --compartment-id "$COMPARTMENT_OCID" --region "$REGION" --shape 'VM.Standard.A1.Flex' --all --output json | jq -r '.data[] | [.id, ."display-name", ."operating-system", ."operating-system-version", ."lifecycle-state"] | @tsv'
```

Choose an `AVAILABLE` row for the required OS version and image type, then set its first value (`id`) as the GitHub Actions `OCI_IMAGE_OCID` secret. The script uses that ID directly.

Optional **Variables** (same page, _Variables_ tab). These are not secret and are visible in logs:

| Variable                 | Default               | Meaning                                                                         |
| ------------------------ | --------------------- | ------------------------------------------------------------------------------- |
| `OCI_REGION`             | `ap-mumbai-1`         | your home region, e.g. `ap-hyderabad-1`, `eu-frankfurt-1`                       |
| `SHAPE`                  | `VM.Standard.A1.Flex` | instance shape; `VM.Standard.E2.1.Micro` (free AMD) is handy for a test run     |
| `BOOT_VOLUME_GB`         | `100`                 | boot disk size (Always Free total is 200 GB)                                    |
| `DISPLAY_NAME`           | `free-arm-2-12`       | instance name                                                                   |
| `RUN_MINUTES`            | `25`                  | how long one run keeps retrying (keep below the workflow `timeout-minutes: 35`) |
| `RETRY_INTERVAL_SECONDS` | `120`                 | delay between attempts (don't go lower)                                         |

See [`sample.env`](sample.env) for a copyable list of the secret and variable names and their defaults. Do not put real credentials in that example file.

### 7. Run it

**Actions → OCI A1 Auto → Run workflow.** The log looks like this:

```
[10:01:12] Using image: Canonical-Ubuntu-26.04-Minimal-aarch64-...
[10:01:13] Region ap-mumbai-1 | VM.Standard.A1.Flex | trying: 2 OCPU/12 GB
[10:01:14] #1 2 OCPU/12 GB: out of capacity
```

After that the schedule keeps it running. When Discord notifies you, connect with:

```bash
ssh -i oci_ssh ubuntu@<PUBLIC_IP>
```

(Oracle Linux images use the user `opc` instead of `ubuntu`.)

---

## Security

- **Never commit keys.** `.gitignore` already blocks `.pem`, `oci_ssh*`, `.oci/` and `.env`.
  Check `git status` before every commit.
- **Actions logs of public repositories are public.** Every account-specific value is therefore
  a _secret_ (secrets are masked in logs; variables are not), and the script strips OCIDs, IPs,
  emails, fingerprints, URLs and keys from every line it prints. Instance details are sent to the configured Discord channel.
- **Forks never receive your secrets.** The workflow has no `pull_request` trigger, and scheduled
  workflows are disabled on forks by default.
- **If something leaks:** delete the API key in the OCI Console and create a new one, revoke the
  Discord webhook, and update the GitHub secrets. Removing it from git history is not enough;
  the credential itself must be revoked.
- **Hide your personal email in commits:** GitHub → Settings → Emails → _Keep my email addresses
  private_, then use your `@users.noreply.github.com` address in `git config user.email`.

---

## Tips

- **Upgrading to Pay As You Go** is widely reported to make A1 capacity much easier to get. You are
  not charged while you stay within the Always Free limits (A1: 2 OCPU / 12 GB total since mid-2026; 200 GB block
  storage), but set up a **budget alert** (Billing → Budgets) just in case.
- GitHub disables scheduled workflows after 60 days without repository activity. Re-enable it from
  the Actions tab if needed.
- To run again later: **Actions → OCI A1 Auto → Enable workflow**.

### Private repositories

Private repositories get 2,000 free Actions minutes per month. Set the variable `RUN_MINUTES=1`
and keep the cron in `.github/workflows/oci-auto.yml` at `7,37 * * * *`, otherwise the
minutes run out quickly.

## Running locally or on a Linux server

```bash
pip install -r requirements.txt
export OCI_USER_OCID=... OCI_TENANCY_OCID=... OCI_FINGERPRINT=...
export OCI_PRIVATE_KEY="$(cat ~/.oci/oci_api_key.pem)"
export SSH_PUBLIC_KEY="$(cat oci_ssh.pub)"
# A large RUN_MINUTES makes the script loop until it gets an instance
RUN_MINUTES=100000 python oracle_auto.py
```

---

## Disclaimer

This project only uses Oracle's official API. You are responsible for complying with the Oracle
Cloud and GitHub terms of service for your own accounts.
