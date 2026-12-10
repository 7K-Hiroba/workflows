FROM golang:1.27.5-bookworm@sha256:98a349c745bacbe5a9d82c4bdf1547eae9ce476a7e40a950b9b3fde86dc958f4 AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/workflows-scaffold ./cmd/workflows-scaffold

FROM gcr.io/distroless/static-debian13:nonroot@sha256:89e00a7e78df216bcbf495e7f43135f03ddbd3e98024a4104731872d6c8cf3c6
COPY --from=build /out/workflows-scaffold /usr/local/bin/workflows-scaffold
ENV SCAFFOLD_HTTP=true
EXPOSE 8080
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/workflows-scaffold"]
