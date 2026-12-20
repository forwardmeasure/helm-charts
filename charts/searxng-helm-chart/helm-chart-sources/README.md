# SearXNG

Use one private HTTP endpoint for one or more approved providers. For a release called `research-search` in `forwardmeasure-agent-ensemble`, send a form POST to `http://research-search.forwardmeasure-agent-ensemble.svc:8080/search`. There is no public ingress.

## Choosing providers

```bash
curl --fail --silent --show-error \
  http://research-search.forwardmeasure-agent-ensemble.svc:8080/search \
  --data-urlencode 'format=json' \
  --data-urlencode 'engines=brave,duckduckgo' \
  --data-urlencode 'q="Apache Software Foundation"'
```

Use `engines=brave` or `engines=duckduckgo` to select one. With the provider map, the engines are available for explicit selection and disabled for default category searches. Construct the selection from an authorised list. Use literal terms and disallow engine shortcuts and other control syntax in user input. SearXNG ignores unknown names. Never interpret an unconfigured recipient as a successful search. Check `unresponsive_engines` even on HTTP 200. The `engines` on a result identify the sources that returned it.

## Deployment

```yaml
enabled: true
generateSecret: true
proxy:
  managed: true
providers:
  brave: {enabled: true}
  duckduckgo: {enabled: true}
```

The release contains a single search service and one internal outbound proxy. The proxy accepts traffic only from the search pods. Its allowlist includes the destinations of enabled providers only. Clients use the search service for all queries. Both workloads can be replicated. The readiness probe checks the configured engine list without contacting an upstream.

The existing External Secrets Operator generates one key for this service. To use an existing Secret, set `generateSecret: false` and set `existingSecret` to its name. It must contain `secret-key`. Neither pinned public web adapter needs a provider API key. Review the upstream terms and rate limits before use.

The ingress policy selects callers in the same namespace with `app.kubernetes.io/name: entity-research`. Verify NetworkPolicy enforcement and other additive policies. For node-local DNS, add the IPv4 addresses to `dnsIPv4`. The managed proxy allows HTTPS CONNECT on port 443 to the configured subset of `search.brave.com` and `html.duckduckgo.com`. It disables query logging and caching. Alternatively configure `proxy.managed: false` and set the approved proxy namespace, service, pod name label and port. External proxies must enforce the destination list. This mode also supports the keys `bing-news`, `google-news` and `wikipedia`. Set an operator contact in `contactUrl` using mailto for Wikipedia.

## Upgrading from 0.1.1

The shared endpoint replaces the provider-specific service names. Change the caller's base address when upgrading. The former per-provider secrets and settings become release-wide settings. Remove any individual secret and contact overrides before upgrading. The chart uses a distinct pod selector so that a rolling upgrade cannot send shared requests to old single-provider pods. Withdrawing a provider leaves the endpoint unchanged. Remove the provider from the agent's approved catalogue first, then disable it in the release. Disabling all providers removes the service.

Existing single-engine installations that use `engine` instead of the provider map retain their service name, selectors and default engine.
