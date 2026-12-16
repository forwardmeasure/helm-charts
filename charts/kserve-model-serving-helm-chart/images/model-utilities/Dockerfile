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
# The model download init container: the Hugging Face client and model-download-lib.sh, which
# downloads a model's weights into the shared model cache.
# build_chart_images.sh passes the base pinned by digest.
ARG PYTHON_BASE_IMAGE=python:3.11.15-slim-trixie
FROM ${PYTHON_BASE_IMAGE}

ARG KUBECTL_VERSION=v1.36.2

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HUB_ENABLE_HF_TRANSFER=1 \
    HF_HUB_DISABLE_PROGRESS_BARS=0 \
    HF_HUB_VERBOSITY=info

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl wget ca-certificates jq \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

RUN curl -fLO "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl" \
    && chmod +x kubectl \
    && mv kubectl /usr/local/bin/kubectl

RUN ln -s /usr/local/bin/hf /usr/local/bin/huggingface-cli || true

COPY --chmod=755 model-download-lib.sh /usr/local/lib/model-download-lib.sh

CMD ["hf", "--help"]
