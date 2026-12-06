---
name: qux-dns
description: >
  Library, not a command: the DNS record logic and the API plumbing that the qux DNS and mail
  skills import (qux-porkbun, qux-porkbun-eninesites, qux-forwardemail, qux-mail, qux-aws-ses).
  Nothing here runs on its own.
user-invocable: false
disable-model-invocation: true
---

# qux-dns

Two modules, imported by the skills that change DNS. Neither names a DNS provider.

- `dns_records.py`: a DNS record (`Record`) in one normal form, the domain-name parser, the RFC
  rules that hold for any DNS (one CNAME alone at its name, one SPF and one DMARC record per
  name), the plan and its rows, and `converge`, which dry-runs or writes a plan through a `Zone`.
  `Zone` and `Provider` are the interface a DNS provider implements; `porkbun_client.py` is the
  one implementation.
- `api_client.py`: the refusal that means exit 2, the credentials files, and the one `http`
  function every API client calls.

**Why:** one home for what every provider and every mail service shares, so a new provider or
a new service is one module. The directory ships through `./install` like every skill, so the
skills that import it find it beside them; this file keeps it out of the skill list.
