FROM rust:1.96-bookworm AS build
RUN cargo install dogwood-cli --version 1.2.0 --locked --no-default-features --jobs 4

FROM debian:bookworm-slim
COPY --from=build /usr/local/cargo/bin/dogwood /usr/local/bin/dogwood
WORKDIR /app
COPY policy policy
ENTRYPOINT ["dogwood"]
CMD ["replay","policy/after-edit.dw","--policy-schema","policy/history.cedarschema","--trace","policy/history.log"]
