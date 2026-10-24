FROM agentone-provider-lab:c784517937ae158b
COPY --chown=10001:10001 console /app/console
COPY --chown=10001:10001 examples /app/examples
CMD ["python", "-m", "console.v2_main"]
