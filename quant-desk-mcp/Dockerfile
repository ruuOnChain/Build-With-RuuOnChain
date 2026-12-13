# The desk under its own user, away from the agent's shell. State lives in the /desk volume.
FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY quantdesk ./quantdesk
RUN pip install --no-cache-dir . && useradd --create-home desk && mkdir /desk && chown desk /desk
USER desk
ENV QUANTDESK_POLICY=/desk/policy.toml
VOLUME /desk
ENTRYPOINT ["quantdesk"]
CMD ["serve"]
