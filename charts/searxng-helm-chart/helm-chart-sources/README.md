# SearXNG

This chart installs a private JSON search service with one selected engine. It has no public route. Use separate Helm releases for Brave and DuckDuckGo so that a caller choosing one engine has a distinct destination and a distinct egress policy. The default values install no resources.

## Quick start

For a cluster with External Secrets Operator (ESO), its Password generator and NetworkPolicy enforcement, use the following values for Brave. For DuckDuckGo use a separate release name and set `engine: duckduckgo`.

```yaml
enabled: true
engine: brave
generateSecret: true
proxy:
  managed: true
```

The existing ESO controller generates a 64-character value once per release. Use an existing Secret with key `secret-key` by setting `existingSecret` instead of `generateSecret`. No secret values are placed in Helm's configuration. The pinned web adapters for these two engines do not use provider API keys. Upstream access may be rate limited. Review source terms before enabling automated searches.

## Networking

Use the release name as the HTTP service name on port 8080. The ingress policy selects callers in the same namespace with `app.kubernetes.io/name: entity-research`. The deployment checks the actual engine list before becoming ready. That check does not send an upstream query.

The managed proxy permits HTTPS CONNECT on port 443 to `search.brave.com` or `html.duckduckgo.com`, according to the release. It has no public ingress. It disables query logging and caching. The search pod can reach that proxy and DNS. Confirm that the cluster enforces NetworkPolicy and that other additive policies do not widen access. Where node-local DNS is enabled, supply the resolver addresses in `dnsIPv4`. Each entry opens only port 53 for that IPv4 address.

Alternatively set `proxy.managed: false` and provide an approved proxy's namespace, service, pod name label and port. The external proxy must enforce the permitted destination list. This mode also supports `bing news`, `google news` and `wikipedia`. Wikipedia requires the operator's monitored `contactUrl` in mailto form.

```yaml
enabled: true
engine: brave
existingSecret: research-brave
proxy:
  namespace: gateways
  service: research
  podName: research-egress
  port: 3128
```

Upgrading a provider changes its configuration checksum and rolls the pods. Withdraw the provider from the research agent's permitted list before uninstalling a release. Use direct connectors for registry data, court records and licensed collections.
