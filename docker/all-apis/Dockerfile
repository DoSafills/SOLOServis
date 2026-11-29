# syntax=docker/dockerfile:1
# Build context: backend/  (docker build -f docker/all-apis/Dockerfile backend)
# El builder corre en la arquitectura del host ($BUILDPLATFORM) y compila para
# la del clúster ($TARGETARCH). Go compila cruzado sin CGO, así que no hace
# falta emular el toolchain. La etapa final sigue siendo $TARGETPLATFORM.
FROM --platform=$BUILDPLATFORM golang:1.27.4-alpine AS builder

# Arquitectura destino (amd64 en UCT, arm64 al construir en local).
ARG TARGETARCH

WORKDIR /app

COPY go.mod go.sum ./
RUN go mod download

COPY . .

# Binario estático y reproducible (sin CGO, sin rutas locales embebidas).
RUN CGO_ENABLED=0 GOOS=linux GOARCH=$TARGETARCH go build -trimpath -ldflags="-s -w" -o all-apis ./cmd/all-apis

FROM alpine:3.22

# UID/GID numéricos: Kubernetes puede verificar runAsNonRoot.
RUN addgroup -S -g 10001 appgroup && adduser -S -u 10001 -G appgroup appuser

WORKDIR /app

COPY --from=builder --chown=10001:10001 /app/all-apis ./all-apis

USER 10001:10001

EXPOSE 8080

CMD ["./all-apis"]
