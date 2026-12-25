#!/bin/sh
# Used by backup.sh and restore.sh:  objects.sh get > objects.tar   |   objects.sh put < objects.tar
# A short-lived pod with rclone copies the bucket (without events/) as a tar stream. Its keys come from the Secret.
set -eu
cd "$(dirname "$0")"
. ./versions.env
case ${1:-} in
  get) run='rclone copy s3:langfuse /tmp/o --exclude "events/**" && mkdir -p /tmp/o && tar -C /tmp/o -cf - .' ;;
  put) run='mkdir -p /tmp/o && tar -C /tmp/o -xf - && rclone copy /tmp/o s3:langfuse' ;;
  *) echo "usage: objects.sh get|put" >&2; exit 2 ;;
esac
pod=objects-$$
trap 'kubectl -n watch delete pod "$pod" --ignore-not-found --wait=false >/dev/null' EXIT
kubectl create -f - >/dev/null <<EOF
apiVersion: v1
kind: Pod
metadata: {name: $pod, namespace: watch}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  containers:
    - name: rclone
      image: $RCLONE_IMAGE
      command: [sleep, "3600"]
      resources: {limits: {memory: 256Mi}}
      env:
        - {name: RCLONE_CONFIG_S3_TYPE, value: s3}
        - {name: RCLONE_CONFIG_S3_PROVIDER, value: SeaweedFS}
        - {name: RCLONE_CONFIG_S3_ENDPOINT, value: "http://langfuse-s3-all-in-one:8333"}
        - {name: RCLONE_CONFIG_S3_ACCESS_KEY_ID, valueFrom: {secretKeyRef: {name: watch-secrets, key: s3-user}}}
        - {name: RCLONE_CONFIG_S3_SECRET_ACCESS_KEY, valueFrom: {secretKeyRef: {name: watch-secrets, key: s3-password}}}
EOF
kubectl -n watch wait --for=condition=Ready "pod/$pod" --timeout=3m >/dev/null
kubectl -n watch exec -i "$pod" -- sh -c "$run"
