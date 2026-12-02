"""
OCI Always Free A1 "auto".

Keeps trying to launch a VM.Standard.A1.Flex instance (2 OCPU / 12 GB) until
Oracle has capacity, then sends the details to a Discord webhook. Designed to
run from GitHub Actions on a cron, but works the same on any Linux box.

SAFE FOR PUBLIC REPOS: GitHub Actions logs of a public repo are public, so this
script never prints OCIDs, IPs, emails or names of your resources. Everything
it logs goes through redact(); instance details are sent to Discord.

All configuration comes from environment variables (see README.md).
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import oci

IN_GITHUB = os.environ.get("GITHUB_ACTIONS") == "true"

# --------------------------------------------------------------------------- #
# Redaction - nothing identifying may reach the (public) log
# --------------------------------------------------------------------------- #

_REDACT_PATTERNS = [
    (re.compile(r"ocid1\.[A-Za-z0-9._-]+"), "ocid1.***"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "x.x.x.x"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "***@***"),
    (re.compile(r"\b[A-Za-z0-9]{4}:[A-Z]{2}-[A-Z]+-\d-(AD-\d)\b"), r"****:\1"),
    (re.compile(r"(?:[0-9a-f]{2}:){15}[0-9a-f]{2}", re.I), "**:**"),
    (re.compile(r"-----BEGIN[\s\S]*?-----END[^-]*-----"), "[private key]"),
    (re.compile(r"https?://\S+"), "[url]"),  # SDK errors embed OCIDs in URLs
]


def redact(text):
    text = str(text)
    for pattern, repl in _REDACT_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def mask(value):
    """Ask GitHub to mask a value we discovered at runtime (belt and braces)."""
    if IN_GITHUB and value:
        print(f"::add-mask::{value}", flush=True)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {redact(msg)}", flush=True)


def fail(msg):
    log(f"ERROR: {msg}")
    sys.exit(1)


def describe_error(err):
    """Short, safe description of an OCI ServiceError (its str() leaks OCIDs)."""
    return redact(f"HTTP {err.status} {err.code}: {err.message}")


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #


def env(name, default=None, required=False):
    value = os.environ.get(name, "").strip()
    if not value:
        if required:
            fail(f"Missing required setting: {name}")
        return default
    return value


TENANCY = env("OCI_TENANCY_OCID", required=True)
OCI_CONFIG = {
    "user": env("OCI_USER_OCID", required=True),
    "tenancy": TENANCY,
    "fingerprint": env("OCI_FINGERPRINT", required=True),
    "key_content": env("OCI_PRIVATE_KEY", required=True),
    "region": env("OCI_REGION", "ap-mumbai-1"),
}
if env("OCI_KEY_PASSPHRASE"):
    OCI_CONFIG["pass_phrase"] = env("OCI_KEY_PASSPHRASE")

COMPARTMENT = env("OCI_COMPARTMENT_OCID", TENANCY)
SSH_PUBLIC_KEY = env("SSH_PUBLIC_KEY", required=True)
if "PRIVATE KEY" in SSH_PUBLIC_KEY or not SSH_PUBLIC_KEY.startswith(("ssh-", "ecdsa-")):
    fail("SSH_PUBLIC_KEY must be the contents of your .pub file (starts with 'ssh-rsa'). "
         "It looks like a private key was pasted - never use the private key here.")

SUBNET_OCID = env("OCI_SUBNET_OCID")                  # auto-detected if empty
IMAGE_OCID = env(
    "OCI_IMAGE_OCID",
    "ocid1.image.oc1.ap-mumbai-1.aaaaaaaaxeffcwniqjfiibmx6fnpovtereie3uuyqzw7twgynewxwffjcavq",
)  # Canonical Ubuntu 26.04 Minimal aarch64, build 2026.11.05-0
AVAILABILITY_DOMAIN = env("OCI_AVAILABILITY_DOMAIN")  # auto-detected if empty

SHAPE = env("SHAPE", "VM.Standard.A1.Flex")
# Fixed shapes take no size; Flex always uses 2 OCPU / 12 GB.
IS_FLEX = SHAPE.endswith(".Flex")
SHAPE_CONFIGS = [(2, 12)] if IS_FLEX else [(0, 0)]
BOOT_VOLUME_GB = int(env("BOOT_VOLUME_GB", "100"))
DISPLAY_NAME = env("DISPLAY_NAME", "free-arm-2-12")
OS_NAME = env("OS_NAME", "Canonical Ubuntu")
OS_VERSION = env("OS_VERSION", "26.04")

RETRY_INTERVAL = int(env("RETRY_INTERVAL_SECONDS", "120"))
RUN_MINUTES = float(env("RUN_MINUTES", "25"))  # how long one run keeps trying

DISCORD_WEBHOOK = env("DISCORD_WEBHOOK")

NO_RETRY = oci.retry.NoneRetryStrategy()

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def set_github_output(key, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{key}={value}\n")


def send_discord(message):
    if not DISCORD_WEBHOOK:
        log("Discord webhook not configured - skipping notification.")
        return
    payload = json.dumps({
        "content": f"<@1027200968846213181> {message}",
        "allowed_mentions": {"users": ["1027200968846213181"]},
    }).encode()
    webhook = urlsplit(DISCORD_WEBHOOK)
    if webhook.scheme != "https" or webhook.hostname not in ("discord.com", "discordapp.com") or not webhook.path.startswith("/api/webhooks/"):
        log("Invalid Discord webhook URL - skipping notification.")
        return
    request = urllib.request.Request(
        DISCORD_WEBHOOK,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "MyDiscordBot (https://example.com, 1.0)",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30):
            log("Discord notification sent.")
    except urllib.error.HTTPError as exc:  # never let notification failure hide a created instance
        log(f"Discord notification failed (HTTP {exc.code}).")
    except Exception as exc:
        log(f"Discord notification failed: {type(exc).__name__}.")


def is_capacity_error(err):
    return "capacity" in f"{err.code} {err.message}".lower()


def find_existing_instance(compute):
    instances = oci.pagination.list_call_get_all_results(
        compute.list_instances, compartment_id=COMPARTMENT, display_name=DISPLAY_NAME
    ).data
    for inst in instances:
        if inst.lifecycle_state not in ("TERMINATED", "TERMINATING"):
            return inst
    return None


def pick_availability_domain(identity):
    if AVAILABILITY_DOMAIN:
        return AVAILABILITY_DOMAIN
    ads = identity.list_availability_domains(compartment_id=TENANCY).data
    if not ads:
        fail("No availability domains found - check region / credentials.")
    mask(ads[0].name)
    return ads[0].name


def pick_subnet(network):
    if SUBNET_OCID:
        return SUBNET_OCID
    subnets = oci.pagination.list_call_get_all_results(
        network.list_subnets, compartment_id=COMPARTMENT, lifecycle_state="AVAILABLE"
    ).data
    public = [s for s in subnets if not s.prohibit_public_ip_on_vnic]
    # A public subnet is only reachable if its route table points at an internet gateway.
    usable = [s for s in public if has_internet_route(network, s.route_table_id)]
    if not usable:
        fail("No public subnet with an internet gateway found. In the OCI console: "
             "Networking > Virtual Cloud Networks > Start VCN Wizard > "
             "'Create VCN with Internet Connectivity'.")
    log(f"Internet-connected public subnet found ({len(usable)} available, using the first).")
    return usable[0].id


def has_internet_route(network, route_table_id):
    try:
        rules = network.get_route_table(route_table_id).data.route_rules or []
    except oci.exceptions.ServiceError:
        return False
    return any(r.network_entity_id and r.network_entity_id.startswith("ocid1.internetgateway")
               and r.destination == "0.0.0.0/0" for r in rules)


def pick_image(compute):
    if IMAGE_OCID:
        return IMAGE_OCID
    images = compute.list_images(
        compartment_id=COMPARTMENT,
        operating_system=OS_NAME,
        shape=SHAPE,
        sort_by="TIMECREATED",
        sort_order="DESC",
    ).data
    # OCI's version value includes the flavor and architecture, e.g. "26.04 Minimal aarch64".
    chosen = next((i for i in images
                   if i.operating_system_version.split()[0] == OS_VERSION
                   and "minimal" in i.operating_system_version.lower()
                   and "aarch64" in i.operating_system_version.lower()
                   and i.lifecycle_state == "AVAILABLE"), None)
    if chosen is None:
        fail(f"No Ubuntu {OS_VERSION} Minimal aarch64 image found for {SHAPE} "
             f"in {OCI_CONFIG['region']}. Confirm the workflow region or set OCI_IMAGE_OCID.")
    log(f"Using image: {chosen.display_name}")  # public Oracle image name, not secret
    return chosen.id


def notify_instance(inst, state, compute, network):
    ip = public_ip_of(compute, network, inst.id)
    mask(ip)
    ip_text = ip or "(not assigned yet - check the console)"
    shape = inst.shape
    if inst.shape_config:
        shape += (f" ({inst.shape_config.ocpus:g} OCPU/"
                  f"{inst.shape_config.memory_in_gbs:g} GB)")
    log(f"SUCCESS: instance is {state}. Details sent to Discord (not logged).")
    send_discord(
        f"🎉 OCI instance created!\n\n"
        f"Name: {inst.display_name}\n"
        f"Shape: {shape}\n"
        f"Region: {OCI_CONFIG['region']}\n"
        f"State: {state}\n"
        f"Public IP: {ip_text}\n"
        f"OCID: {inst.id}\n\n"
        f"Connect: `ssh -i <your-private-key> ubuntu@{ip_text}`\n"
        "(Oracle Linux images use `opc` instead of `ubuntu`.)"
    )


def public_ip_of(compute, network, instance_id):
    atts = compute.list_vnic_attachments(
        compartment_id=COMPARTMENT, instance_id=instance_id
    ).data
    for att in atts:
        if att.lifecycle_state == "ATTACHED":
            vnic = network.get_vnic(att.vnic_id).data
            if vnic.public_ip:
                return vnic.public_ip
    return None


def wait_until_running(compute, instance_id, timeout=600, interval=30):
    end = time.time() + timeout
    state = None
    while time.time() < end:
        state = compute.get_instance(instance_id).data.lifecycle_state
        if state in ("RUNNING", "TERMINATED", "TERMINATING"):
            return state
        time.sleep(interval)
    return state


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #


def run():
    identity = oci.identity.IdentityClient(OCI_CONFIG)
    compute = oci.core.ComputeClient(OCI_CONFIG)
    network = oci.core.VirtualNetworkClient(OCI_CONFIG)

    existing = find_existing_instance(compute)
    if existing:
        log(f"Existing instance is {existing.lifecycle_state}; checking for RUNNING.")
        state = wait_until_running(compute, existing.id)
        if state == "RUNNING":
            notify_instance(existing, state, compute, network)
            set_github_output("done", "true")
            return
        if state not in ("TERMINATED", "TERMINATING"):
            log("Instance is still starting after 10 minutes; scheduled run will check again.")
            return
        log(f"Existing instance went to {state}; retrying launch.")

    ad = pick_availability_domain(identity)
    subnet_id = pick_subnet(network)
    image_id = pick_image(compute)
    sizes = ", ".join(f"{o:g} OCPU/{m:g} GB" for o, m in SHAPE_CONFIGS) if IS_FLEX else "fixed size"
    log(f"Region {OCI_CONFIG['region']} | {SHAPE} | trying: {sizes}")

    deadline = time.time() + RUN_MINUTES * 60
    attempt = 0
    while True:
        attempt += 1
        wait = RETRY_INTERVAL
        limit_hits = 0

        for ocpus, mem in SHAPE_CONFIGS:
            size = f"{ocpus:g} OCPU/{mem:g} GB" if IS_FLEX else "fixed size"
            details = oci.core.models.LaunchInstanceDetails(
                compartment_id=COMPARTMENT,
                availability_domain=ad,
                display_name=DISPLAY_NAME,
                shape=SHAPE,
                shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
                    ocpus=ocpus, memory_in_gbs=mem
                ) if IS_FLEX else None,
                source_details=oci.core.models.InstanceSourceViaImageDetails(
                    image_id=image_id, boot_volume_size_in_gbs=BOOT_VOLUME_GB
                ),
                create_vnic_details=oci.core.models.CreateVnicDetails(
                    subnet_id=subnet_id, assign_public_ip=True
                ),
                metadata={"ssh_authorized_keys": SSH_PUBLIC_KEY},
            )
            try:
                inst = compute.launch_instance(details, retry_strategy=NO_RETRY).data
            except oci.exceptions.ServiceError as err:
                if is_capacity_error(err):
                    log(f"#{attempt} {size}: out of capacity")
                    time.sleep(3)
                    continue
                if err.status == 429:
                    log(f"#{attempt} rate limited (429) - backing off")
                    wait = RETRY_INTERVAL * 3
                    break
                if err.code == "LimitExceeded" or "limit" in (err.message or "").lower():
                    # Quota may already be in use by another instance.
                    log(f"#{attempt} {size}: service limit exceeded")
                    limit_hits += 1
                    if limit_hits == len(SHAPE_CONFIGS):
                        send_discord(
                            "OCI auto stopped: Oracle refused the 2 OCPU / 12 GB instance due to a service limit. "
                            "Check whether your free A1 quota is already in use."
                        )
                        set_github_output("done", "true")
                        return
                    continue
                raise

            mask(inst.id)
            log(f"Launch accepted with {size}! Waiting for RUNNING...")
            state = wait_until_running(compute, inst.id)
            if state in ("TERMINATED", "TERMINATING"):
                log(f"Instance went to {state} (capacity reclaimed). Retrying.")
                continue
            if state != "RUNNING":
                log("Instance is still starting after 10 minutes; scheduled run will check again.")
                return

            notify_instance(inst, state, compute, network)
            set_github_output("done", "true")
            return

        if time.time() + wait > deadline:
            log(f"No capacity this run ({attempt} attempt(s)). Next scheduled run will retry.")
            return
        time.sleep(wait)


def main():
    # Never let a raw traceback reach the log: OCI errors embed OCIDs and URLs.
    try:
        run()
    except oci.exceptions.ServiceError as err:
        hint = ""
        if err.status in (401, 404):
            hint = " (check OCI_USER_OCID / OCI_TENANCY_OCID / OCI_FINGERPRINT / OCI_PRIVATE_KEY and policies)"
        fail(describe_error(err) + hint)
    except oci.exceptions.InvalidConfig as err:
        fields = err.args[0] if err.args and isinstance(err.args[0], dict) else {}
        fail(f"Invalid OCI config, check these secrets: {', '.join(fields) or 'unknown'}")
    except Exception as err:
        fail(f"{type(err).__name__}: {err}")


if __name__ == "__main__":
    main()
