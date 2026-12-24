#!/bin/sh
# 20 containers in four namespaces (product-a .. product-d), each writing RATE lines a second (10: 200 together).
#   load.sh start [RATE]  |  load.sh kill-one  |  load.sh stop
# kill-one removes product-b/talk-2 for good and prints its last line, which holds the number of lines it wrote.
set -eu
cd "$(dirname "$0")"
case ${1:-} in
  start)
    for p in a b c d; do
      kubectl create namespace product-$p >/dev/null
      kubectl -n product-$p create configmap loggen --from-file=loggen.py >/dev/null
      for i in 1 2 3 4 5; do cat <<EOF
---
apiVersion: v1
kind: Pod
metadata: {name: talk-$i, namespace: product-$p, labels: {product: product-$p}}
spec:
  terminationGracePeriodSeconds: 10
  containers:
    - name: talk
      image: python:3.13-alpine
      command: [python3, /g/loggen.py]
      env: [{name: RATE, value: "${2:-10}"}]
      volumeMounts: [{name: g, mountPath: /g}]
  volumes: [{name: g, configMap: {name: loggen}}]
EOF
      done
    done | kubectl apply -f - >/dev/null ;;
  kill-one)
    kubectl -n product-b logs talk-2 -f --since=1s | grep '^HET' &
    sleep 1
    kubectl -n product-b delete pod talk-2 >/dev/null
    wait ;;
  stop) kubectl delete namespace product-a product-b product-c product-d >/dev/null ;;
  *) echo "usage: load.sh start [RATE] | kill-one | stop" >&2; exit 2 ;;
esac
