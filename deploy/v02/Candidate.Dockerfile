FROM agentone-provider-lab:c784517937ae158b
COPY --chown=10001:10001 provider /app/provider
COPY --chown=10001:10001 examples /app/examples
COPY --chown=10001:10001 validation/v02_remote_vm.py /app/validation/v02_remote_vm.py
COPY --chown=10001:10001 validation/v02_remote_model.py /app/validation/v02_remote_model.py
COPY --chown=10001:10001 validation/v02_remote_standard.py /app/validation/v02_remote_standard.py
COPY --chown=10001:10001 validation/v02_remote_integration.py /app/validation/v02_remote_integration.py
COPY --chown=10001:10001 validation/v02_remote_migration.py /app/validation/v02_remote_migration.py
