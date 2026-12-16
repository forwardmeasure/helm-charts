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
# Stock Superset plus the Python packages in requirements.txt. The stock image ships with no
# PostgreSQL driver, so every Superset pod fails on "No module named 'psycopg2'" when it reaches
# its metadata database; the packages are installed once here, not on every pod start.
# build_chart_images.sh passes the base pinned by digest.
ARG SUPERSET_BASE_IMAGE=apache/superset:6.1.0
FROM ${SUPERSET_BASE_IMAGE}
USER root
COPY requirements.txt /tmp/requirements.txt
RUN set -eux; \
    /app/.venv/bin/python -m ensurepip --upgrade; \
    /app/.venv/bin/python -m pip install --no-cache-dir --upgrade pip setuptools wheel; \
    /app/.venv/bin/python -m pip install --no-cache-dir -r /tmp/requirements.txt; \
    /app/.venv/bin/python -c "import psycopg2; print('psycopg2', psycopg2.__version__)"; \
    /app/.venv/bin/python -c "import authlib; print('authlib', authlib.__version__)"
USER superset
