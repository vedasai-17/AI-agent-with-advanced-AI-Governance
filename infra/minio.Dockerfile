FROM golang:1.25 AS build
ARG RELEASE=RELEASE.2025-10-15T17-29-55Z
WORKDIR /src
RUN curl -fsSL --retry 3 "https://codeload.github.com/minio/minio/tar.gz/refs/tags/${RELEASE}" | tar xz --strip-components=1
RUN CGO_ENABLED=0 go build -p 2 -ldflags="-s -w" -o /bin/minio .
FROM python:3.12-slim
COPY --from=build /bin/minio /usr/local/bin/minio
ENTRYPOINT ["minio"]
