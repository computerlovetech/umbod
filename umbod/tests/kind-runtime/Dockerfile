ARG CORE_IMAGE
FROM scratch AS data
COPY . /opt/umbod-connectors/

FROM ${CORE_IMAGE}
COPY --from=data /opt/umbod-connectors/ /opt/umbod-connectors/
