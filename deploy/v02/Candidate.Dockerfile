FROM agentone-provider-lab:c784517937ae158b
COPY provider /app/provider
COPY examples /app/examples
COPY validation/v02_remote_vm.py /app/validation/v02_remote_vm.py
