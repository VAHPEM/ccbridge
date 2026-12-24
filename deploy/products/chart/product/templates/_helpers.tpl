{{- define "product.meta" -}}
{{- $reserved := list "default" "products" "machine" "watch" "kube-system" "kube-public" "kube-node-lease" -}}
{{- if has .Release.Name $reserved -}}{{- fail (printf "%s is not a name for a product" .Release.Name) -}}{{- end -}}
namespace: {{ .Release.Name }}
labels:
  app.kubernetes.io/part-of: {{ .Release.Name }}
  app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "product.container" -}}
allowPrivilegeEscalation: false
capabilities:
  drop: [ALL]
{{- end -}}

{{- /* How a pod signs in to the database. */ -}}
{{- define "product.pgenv" -}}
- {name: PGHOST, value: db}
- {name: PGUSER, value: product}
- {name: PGDATABASE, value: product}
- name: PGPASSWORD
  valueFrom:
    secretKeyRef: {name: db, key: password}
{{- end -}}

{{- /* One dump: written beside, read back, then named. Call with dict "root" $ "kind" "nightly" or "final". */ -}}
{{- define "product.dumppod" -}}
{{- $db := .root.Values.database -}}
metadata:
  labels: {role: dump}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  enableServiceLinks: false
  securityContext:
    runAsNonRoot: true
    runAsUser: {{ $db.dump.user }}
    runAsGroup: {{ $db.dump.group }}
    seccompProfile: {type: RuntimeDefault}
  containers:
    - name: dump
      image: {{ $db.image }}
      command:
        - bash
        - -euc
        - |
          umask 077
          cd /dumps
          for i in $(seq 60); do pg_isready -q && break; sleep 1; done
          file="{{ .root.Release.Name }}-$(date -u +%Y%m%dT%H%M%SZ)-{{ .kind }}.dump"
          trap 'rm -f "$file.part"' EXIT
          pg_dump --format=custom --file="$file.part"
          pg_restore --list "$file.part" >/dev/null
          mv "$file.part" "$file"
          echo "wrote $file, $(stat -c %s "$file") bytes"
          ls -1 | grep -E -- '-nightly\.dump$' | sort | head -n -{{ $db.dump.keep }} | xargs -r rm -f --
      env:
        {{- include "product.pgenv" .root | nindent 8 }}
      resources:
        requests: {cpu: 10m, memory: 64Mi}
        limits: {cpu: "1", memory: 256Mi, ephemeral-storage: 256Mi}
      securityContext:
        {{- include "product.container" .root | nindent 8 }}
      volumeMounts:
        - {name: dumps, mountPath: /dumps}
  volumes:
    - name: dumps
      persistentVolumeClaim: {claimName: dumps}
{{- end -}}
