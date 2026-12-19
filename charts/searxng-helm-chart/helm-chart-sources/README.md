# SearXNG

One Helm release manages private JSON search for the approved providers. Each enabled provider gets its own internal service, configuration, network policies and, when managed here, forwarding proxy and generated secret. Only the selected upstream is available through each service. There is no public route. The default values install no resources.

## Quick start

This example enables Brave and DuckDuckGo together. It requires an existing External Secrets Operator (ESO) with the Password generator and a cluster that enforces NetworkPolicy.

```yaml
enabled: true
generateSecret: true
proxy:
  managed: true
providers:
  brave: {enabled: true}
  duckduckgo: {enabled: true}
```

With the release name `research-search`, the two internal HTTP destinations are `research-search-brave:8080` and `research-search-duckduckgo:8080`. Install, upgrade and roll back both with the same Helm release. Setting one provider's `enabled` flag to false removes that provider's resources. Withdraw the provider from the research agent's permitted list first.

The existing ESO controller generates one 64-character key per provider. To use an existing Secret for a provider, set `generateSecret: false` and `existingSecret` on its entry. The Secret must contain a `secret-key` entry. Keep secret values outside Helm configuration. The two pinned web adapters work without provider API keys. Review source terms and rate limits before enabling automated searches.

## Networking

The ingress policy selects callers in the same namespace with `app.kubernetes.io/name: entity-research`. The deployment checks the actual engine list before becoming ready. That check does not send an upstream query.

The managed proxy permits HTTPS CONNECT on port 443 to `search.brave.com` or `html.duckduckgo.com`, according to the provider. It has no public ingress. It disables query logging and caching. The search pod can reach that proxy and DNS. Confirm that the cluster enforces NetworkPolicy and that other additive policies do not widen access. Where node-local DNS is enabled, supply the resolver addresses in `dnsIPv4`. Each entry opens only port 53 for that IPv4 address.

Alternatively set `proxy.managed: false` and provide an approved proxy's namespace, service, pod name label and port. The external proxy must enforce the permitted destination list. This mode also supports provider keys `bing-news`, `google-news` and `wikipedia`. Wikipedia requires the operator's monitored `contactUrl` in mailto form.

## Single-engine compatibility

Existing installations that use `engine` retain their original service name and pod selectors. The following example uses the release name for the HTTP service on port 8080. Choose either `engine` or `providers`. Before switching an existing single-engine release to the provider map, update callers to use the provider-specific destinations. Helm cannot automatically take ownership of resources installed under other release names.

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

Use direct connectors for registry data, court records and licensed collections.
