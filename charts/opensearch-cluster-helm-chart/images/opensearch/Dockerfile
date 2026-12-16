#
# Licensed to the Apache Software Foundation (ASF) under one or more
# contributor license agreements. See the NOTICE file distributed with
# this work for additional information regarding copyright ownership.
# The ASF licenses this file to You under the Apache License, Version 2.0
# (the "License"); you may not use this file except in compliance with
# the License. You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# Stock OpenSearch plus the plugins the platform's indices need. The entity-intelligence and
# data-streaming reference-population index settings use the phonetic double-metaphone name filter,
# and the stock image refuses those indices ("Unknown filter type [phonetic]").
# build_chart_images.sh passes the base pinned by digest, at the chart's appVersion.
ARG OPENSEARCH_BASE_IMAGE=opensearchproject/opensearch:3.10.1
FROM ${OPENSEARCH_BASE_IMAGE}
RUN /usr/share/opensearch/bin/opensearch-plugin install --batch \
    analysis-phonetic \
    analysis-icu \
    mapper-size
