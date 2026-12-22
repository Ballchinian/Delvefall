#an outside service emails when a run fails, or when no ping arrives

import os

import requests


def send(failed):
    url = os.environ.get("UPDATE_PING_URL", "").strip()
    if not url:
        return
    try:
        requests.get(url + ("/fail" if failed else ""), timeout=10).raise_for_status()
    except requests.RequestException as e:
        #the error's text holds the address, which is a secret
        print("the alert service was not reached: " + type(e).__name__, flush=True)
