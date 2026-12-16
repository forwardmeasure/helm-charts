# Geocoding Images

This directory contains the custom images used by the geocoding Helm chart.

## Images

- `nominatim`: builds from Ubuntu packages plus `nominatim-db`/`nominatim-api` Python packages, with stable ForwardMeasure entrypoints for API, import, and database waiting.
- `libpostal`: builds `openvenues/libpostal` and the Who's On First Libpostal HTTP service from source.

The images intentionally use Ubuntu base images rather than `mediagis/nominatim`, `pelias/libpostal-service`, or `pelias/libpostal_baseimage`.

## Build And Publish

`images.yaml` declares both images. Publishing the chart builds, pushes, and records them first:

```sh
./publish_charts.sh --chart-name geocoding-helm-chart
```

To build the images without releasing the chart, from the repository root:

```sh
./build_chart_images.sh geocoding-helm-chart
```

The tag is the chart's own `nominatim.image.tag` and `libpostal.image.tag`. The Ubuntu base is pinned
by digest at build time. An image whose inputs have not changed is not rebuilt. The pushed digests
are written to the platform's image inventory and release record.
