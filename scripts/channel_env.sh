#!/bin/bash

ensure_channel_env() {
    local channel_dir="$1"
    local env_file="$channel_dir/.env"
    local example_file="$channel_dir/.env.example"

    [ -n "$channel_dir" ] || return 1

    if [ -f "$env_file" ]; then
        return 0
    fi

    if [ -f "$example_file" ]; then
        cp "$example_file" "$env_file"
        echo "Created $env_file from .env.example"
        return 0
    fi

    printf 'CORTEX_API_BASE=http://127.0.0.1:8000\n' > "$env_file"
    echo "Created $env_file with default local backend"
}

channel_dependencies_ready() {
    local channel_dir="$1"
    local dotenv_package="$channel_dir/node_modules/dotenv/package.json"

    [ -f "$dotenv_package" ]
}
