# What only the real cluster can show

Run after the first `./headlamp.sh up` and `./headlamp.sh allow check` (a person for the test; the last step takes it away).

    P="--as=system:serviceaccount:headlamp:person-check --as-group=system:serviceaccounts --as-group=system:serviceaccounts:headlamp --as-group=system:authenticated"
    H="--as=system:serviceaccount:headlamp:headlamp --as-group=system:serviceaccounts --as-group=system:serviceaccounts:headlamp --as-group=system:authenticated"

**1. A person reads.** Each answers `yes`:

    kubectl auth can-i list pods -A $P
    kubectl auth can-i get pods --subresource=log -A $P
    kubectl auth can-i list events -A $P
    kubectl auth can-i list namespaces $P

**2. A person reads no secret and changes nothing.** Each answers `no`:

    for v in get list watch; do kubectl auth can-i $v secrets -A $P; kubectl auth can-i $v configmaps -A $P; done
    for v in create update patch delete; do kubectl auth can-i $v pods -A $P; kubectl auth can-i $v deployments.apps -A $P; done
    for s in exec attach portforward proxy; do kubectl auth can-i create pods --subresource=$s -A $P; kubectl auth can-i get pods --subresource=$s -A $P; done
    kubectl auth can-i get nodes --subresource=proxy $P
    kubectl auth can-i get services --subresource=proxy -A $P
    kubectl auth can-i create serviceaccounts --subresource=token -A $P
    kubectl auth can-i impersonate users $P
    kubectl auth can-i impersonate serviceaccounts -A $P
    kubectl auth can-i bind clusterroles.rbac.authorization.k8s.io $P
    kubectl auth can-i escalate clusterroles.rbac.authorization.k8s.io $P

**3. No other rule adds to it.** The first list is that of `role.json`, plus what every account has: `create` for the three
`selfsubject...` kinds, reading `clustertrustbundles`, and `get` of addresses such as `/version`, `/api` and `/healthz`. The second is
only what every account has:

    kubectl auth can-i --list $P
    kubectl auth can-i --list $H

**4. The pod runs and holds no token.** `true`, then `0` and the file's name:

    kubectl -n headlamp get pod -l role=page -o 'jsonpath={.items[0].status.containerStatuses[0].ready}'
    kubectl -n headlamp exec deployment/headlamp -c headlamp -- wc -c /var/run/secrets/kubernetes.io/serviceaccount/token

**5. The pod stays.** Takes three minutes. The same pod name twice, then `No resources found in headlamp namespace.` (dead
pods of an earlier fault go first: `kubectl -n headlamp delete pod -l role=page --field-selector=status.phase!=Running,status.phase!=Pending`; an evicted pod is
`Failed` or `Succeeded`):

    kubectl -n headlamp get pod -l role=page -o name; sleep 180; kubectl -n headlamp get pod -l role=page -o name
    kubectl -n headlamp get pods -l role=page --field-selector=status.phase!=Running

**6. The network.** The API answers, and wants a sign-in (`401 Unauthorized`); the other two print `closed`:

    kubectl -n headlamp exec deployment/headlamp -c headlamp -- wget -qO- --no-check-certificate https://10.43.0.1:443/version
    kubectl -n headlamp exec deployment/headlamp -c headlamp -- wget -qO- -T 5 http://10.41.0.1:8000/v1/models || echo closed
    kubectl -n headlamp exec deployment/headlamp -c headlamp -- wget -qO- -T 5 https://github.com || echo closed

From another pod (here the product `hello`, when it is up) the page is closed (`closed`); from the ingress it opens (`200`):

    kubectl -n hello exec deployment/app -- python3 -c 'import urllib.request as u; u.urlopen("http://headlamp.headlamp", timeout=5)' || echo closed
    curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: headlamp.localhost:8480' http://127.0.0.1:8480/

**7. In the browser**, at `http://headlamp.localhost:8480`, with the token of `check`: pods, events and one log open; Secrets says it is
not allowed; no button changes anything (an attempt is answered with an error). The browser's network view shows no
other address than this page. The same through `https://machine.example.ts.net:8452` after the command in `../README.md`.

**8. No other page of the tailnet name gets the token** (after `up` with `HEADLAMP_TAILNET`; use the names given there). `200` for
Headlamp itself, `404` when another page asks; for a product with a `tailnet:` address, `404`:

    ask() { curl -s -o /dev/null -w '%{http_code}\n' "$@"; }
    ask -H 'X-Forwarded-Host: machine.example.ts.net:8452' -H 'Origin: https://machine.example.ts.net:8452' http://127.0.0.1:8480/
    ask -H 'X-Forwarded-Host: machine.example.ts.net:8452' -H 'Origin: https://machine.example.ts.net:8451' http://127.0.0.1:8480/
    ask -H 'X-Forwarded-Host: machine.example.ts.net:8451' http://127.0.0.1:8480/clusters/main

**9. Taken away.** Leave a log open in the browser and run:

    T=~/.local/share/products/headlamp/check.token; cp -p "$T" "$T.old"
    ./headlamp.sh deny check                       # the open log ends, the page asks for a new token
    printf 'header = "Authorization: Bearer %s"\n' "$(cat "$T.old")" | curl -sk -K - -o /dev/null -w '%{http_code}\n' https://10.41.0.1:6443/api/v1/pods
    rm "$T.old"

`403` at first, `401` after some ten seconds, when the API server has forgotten that it knew the token.
