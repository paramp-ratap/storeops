FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm

# StoreOps has no Yarn dependency. The base image includes a stale Yarn APT source.
RUN rm -f /etc/apt/sources.list.d/yarn.list /etc/apt/sources.list.d/yarn.sources
