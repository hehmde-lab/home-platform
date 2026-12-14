FROM --platform=$BUILDPLATFORM golang:1.27.5-trixie AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download && go mod verify
COPY *.go ./
COPY web/ ./web/
ENV CGO_ENABLED=0
RUN go test -mod=readonly ./...
ARG TARGETOS
ARG TARGETARCH
RUN GOOS=$TARGETOS GOARCH=$TARGETARCH go build -mod=readonly -trimpath -o /atlas .

FROM scratch AS runtime
COPY --link --from=build /atlas /atlas
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["/atlas"]
