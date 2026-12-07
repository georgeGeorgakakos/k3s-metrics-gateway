# swch-vm-power: Green Coding "Cloud Energy" (XGBoost on SPECpower, MIT) for k3s nodes in VMs.
# Built and pushed by .github/workflows/release.yml as ghcr.io/<owner>/swch-vm-power:<version>
# (linux/amd64, linux/arm64). Local build:
#   docker build -t swch-vm-power:dev energy/derived/images/vm-power
FROM python:3.12-slim AS src
ARG CLOUD_ENERGY_REF=6ad25fdaa22624f00f2c193f64ed6a89cf4ca483
ARG SPEC_POWER_DATA_REF=9c0263505e4d49754452f8fce3ec20f12f253565
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git clone https://github.com/green-coding-solutions/cloud-energy.git ce \
 && git -C ce checkout "${CLOUD_ENERGY_REF}" \
 && git clone https://github.com/green-coding-solutions/spec-power-data.git ce/spec-power-data \
 && git -C ce/spec-power-data checkout "${SPEC_POWER_DATA_REF}" \
 && mkdir -p /out/spec-power-data \
 && cp ce/xgb.py ce/LICENSE /out/ \
 && cp -r ce/spec-power-data/data ce/spec-power-data/cpu-spec-sheets ce/spec-power-data/LICENSE /out/spec-power-data/

FROM python:3.12-slim
ARG CLOUD_ENERGY_REF=6ad25fdaa22624f00f2c193f64ed6a89cf4ca483
# xgboost-cpu: same "xgboost" module without the CUDA/NCCL wheels; libgomp1 for its OpenMP runtime.
# scikit-learn: xgb.py trains through XGBRegressor (xgboost's scikit-learn API), which raises ImportError without it.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir numpy==2.5.5 pandas==3.1.1 xgboost-cpu==3.4.1 scikit-learn==1.9.1 pyyaml==6.0.3 \
 && useradd -r -u 65532 vmpower
COPY --from=src /out /opt/cloud-energy
COPY vm_power.py /opt/swch/vm_power.py
ENV CLOUD_ENERGY_DIR=/opt/cloud-energy CLOUD_ENERGY_COMMIT=${CLOUD_ENERGY_REF} PYTHONUNBUFFERED=1
USER 65532
ENTRYPOINT ["python", "-I", "/opt/swch/vm_power.py"]
