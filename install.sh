#!/bin/bash

# ── Colours ───────────────────────────────────────────────────
R='\e[0m'; BOLD='\e[1m'
CYAN='\e[0;36m';  BCYAN='\e[1;36m'
GREEN='\e[0;32m'; BGREEN='\e[1;32m'
YELLOW='\e[0;33m'; RED='\e[0;31m'

# ── Box geometry ──────────────────────────────────────────────
W=62
LINE_D=$(printf '═%.0s' {1..62})
LINE_S=$(printf '─%.0s' {1..62})

_center() {
    local t="$1" w="$2" len l r
    len=${#t}; l=$(( (w-len)/2 )); r=$(( w-len-l ))
    [ $l -lt 0 ] && l=0; [ $r -lt 0 ] && r=0
    printf "%*s%s%*s" $l "" "$t" $r ""
}

# Box content line — accounts for multibyte chars in %-Ns padding
_bline() {
    local s="$1" blen vlen extra
    blen=${#s}
    vlen=$(printf '%s' "$s" | wc -m)
    extra=$(( blen - vlen ))
    printf "${BCYAN}║${R}  %-$(( 60 + extra ))s${BCYAN}║${R}\n" "$s"
}

# Section header — single-line box
printm() {
    local t="$1" rpad=$(( W - ${#1} - 2 ))
    printf "\n${CYAN}┌${LINE_S}┐${R}\n"
    printf "${CYAN}│${R}  ${BOLD}%s${R}%*s${CYAN}│${R}\n" "$t" $rpad ""
    printf "${CYAN}└${LINE_S}┘${R}\n\n"
}

print_green() { printf "  ${BGREEN}✓${R}  %s\n" "$1"; }
print_yellow() { printf "  ${YELLOW}⚠${R}  %s\n" "$1"; }
print_info()   { printf "  ${BCYAN}▶${R}  %s\n" "$1"; }
print_err()    { printf "  ${RED}✗${R}  %s\n" "$1"; }
ask()          { printf "  ${CYAN}→${R}  %s" "$1"; }

# ── Globals ───────────────────────────────────────────────────
# Set to 1 by features that only work under the systemd service (display control,
# Intel GPU monitoring) so the scheduling step can recommend the service over cron.
service_recommended=0
SERVICE_FILE=/etc/systemd/system/rpi-mqtt-monitor.service

# ── Prerequisites ─────────────────────────────────────────────
find_python() {
    if python3 --version &>/dev/null; then
        python=$(which python3)
        pip="python3-pip"
        pip_run='pip3'
    else
        python=$(which python)
        pip="python-pip"
        pip_run='pip'
    fi

    if [[ "$python" == *"python"* ]]; then
        print_green "Found: $python"
    else
        print_yellow "Python not found — exiting."
        exit 1
    fi
}

check_and_install_pip() {
    pip_ver=$(${python} -m pip --version 2>&1)
    if [[ "$pip_ver" == *"No"* ]]; then
        print_info "pip not found — installing..."
        sudo apt install -y $pip
    else
        print_green "Found: $pip"
    fi
}

# ── Virtual environment ───────────────────────────────────────
create_venv() {
    printm "Creating virtual environment"

    if ! dpkg -l 2>/dev/null | grep -q python3-venv; then
        print_info "python3-venv not found — installing..."
        sudo apt-get install -y python3-venv
    else
        print_green "Found: python3-venv"
    fi

    if ! ${python} -m venv rpi_mon_env; then
        print_err "Could not create the virtual environment, see the messages above."
        exit 1
    fi
    print_green "Virtual environment created"

    source rpi_mon_env/bin/activate
    if python3 --version &>/dev/null; then
        python=$(which python3)
    else
        python=$(which python)
    fi
    print_green "Virtual environment activated"
}

install_requirements() {
    printm "Installing requirements"
    if ! $pip_run install -r requirements.txt; then
        print_err "Could not install the required Python packages. Check your network connection and run install.sh again."
        exit 1
    fi
    print_green "Requirements installed"
    deactivate
    print_green "Virtual environment deactivated"
}

# ── Configuration ─────────────────────────────────────────────
# Escape a user-supplied string so it can be used as the replacement part of a
# `sed s|...|REPL|` command. Escapes backslash, ampersand and the | delimiter,
# so values containing /, &, \ or | no longer corrupt config.py.
sed_escape() {
    printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g'
}

# Set a text setting in config.py to exactly what the user typed. Backslashes and
# quotes are escaped for the Python string first, then the result for sed.
set_config_text() {
    local key="$1" value
    value=$(printf '%s' "$2" | sed -e 's/[\\"]/\\&/g')
    sed -i "s|^${key} = .*|${key} = \"$(sed_escape "$value")\"|" src/config.py
}

mqtt_configuration() {
    printm "MQTT Settings"

    ask "MQTT host: "
    read -r HOST
    set_config_text mqtt_host "$HOST"

    ask "MQTT user: "
    read -r USER
    set_config_text mqtt_user "$USER"

    ask "MQTT password: "
    IFS= read -r PASS
    set_config_text mqtt_password "$PASS"

    ask "Use SSL/TLS for the MQTT connection? [y/N] "
    read SSL
    printf "\n"
    default_port=1883
    tls_on=0
    if [[ "$SSL" =~ ^([yY][eE][sS]|[yY])$ ]]; then
        sed -i "s/mqtt_tls = False/mqtt_tls = True/" src/config.py
        tls_on=1
        default_port=8883
        print_info "TLS enabled — for a self-signed broker cert, set mqtt_tls_ca_certs or mqtt_tls_insecure in src/config.py."
    fi

    ask "Use WebSockets for the MQTT connection? [y/N] "
    read WS
    printf "\n"
    if [[ "$WS" =~ ^([yY][eE][sS]|[yY])$ ]]; then
        sed -i "s/mqtt_websockets = False/mqtt_websockets = True/" src/config.py
        if [ "$tls_on" = "1" ]; then default_port=8084; else default_port=9001; fi
        ask "WebSocket path (default: /mqtt): "
        read -r WSPATH
        if [ -z "$WSPATH" ]; then WSPATH=/mqtt; fi
        set_config_text mqtt_websocket_path "$WSPATH"
    fi

    ask "MQTT port (default: ${default_port}): "
    read -r PORT
    if [ -z "$PORT" ]; then PORT=${default_port}; fi
    set_config_text mqtt_port "$PORT"

    ask "MQTT topic prefix (default: rpi-MQTT-monitor): "
    read -r TOPIC
    if [ -z "$TOPIC" ]; then TOPIC=rpi-MQTT-monitor; fi
    set_config_text mqtt_topic_prefix "$TOPIC"

    ask "MQTT UNS structure (default: empty): "
    read -r UNS
    if [[ -n "$UNS" && ! "$UNS" =~ /$ ]]; then UNS="${UNS}/"; fi
    set_config_text mqtt_uns_structure "$UNS"

    ask "Enable display/monitor control? [y/N] "
    read CONTROL
    printf "\n"
    if [[ "$CONTROL" =~ ^([yY][eE][sS]|[yY])$ ]]; then
        configure_display_control
    fi

    ask "Publish sleep/wake (suspend/resume) state to Home Assistant? [y/N] "
    read SLEEPSTATE
    printf "\n"
    if [[ "$SLEEPSTATE" =~ ^([yY][eE][sS]|[yY])$ ]]; then
        sed -i "s/sleep_state = False/sleep_state = True/" src/config.py
        service_recommended=1
        print_green "Sleep state sensor enabled (needs the systemd service)"
    fi
    finish_message="MQTT broker"
}

# Enable display control and set up the backend that set_display_power() will use
# at runtime (xset for X11, wlr-randr for wlroots Wayland, vcgencmd for Raspberry
# Pi, ddcutil for GNOME/generic Wayland). Mirrors that function's backend priority.
configure_display_control() {
    sed -i "s/display_control = False/display_control = True/g" src/config.py
    service_recommended=1

    local session="${XDG_SESSION_TYPE:-unknown}"
    print_info "Detected session type: ${session}"

    if [ "$session" = "x11" ] || { [ "$session" != "wayland" ] && [ -n "${DISPLAY:-}" ]; }; then
        ensure_backend_tool "X11/DPMS" xset x11-xserver-utils
    elif command -v wlr-randr >/dev/null 2>&1; then
        print_green "wlr-randr found — wlroots Wayland backend ready"
    elif command -v vcgencmd >/dev/null 2>&1; then
        print_green "vcgencmd found — Raspberry Pi backend ready"
    else
        setup_ddcutil
    fi
}

# If <cmd> is present the backend is ready; otherwise offer to install <pkg>.
ensure_backend_tool() {
    local label="$1" cmd="$2" pkg="$3"
    if command -v "$cmd" >/dev/null 2>&1; then
        print_green "${cmd} found — ${label} backend ready"
        return
    fi
    ask "${cmd} not found. Install ${pkg} for the ${label} backend? [Y/n] "
    read yn
    printf "\n"
    case $yn in
        [Nn]*) print_yellow "Skipped — install ${pkg} manually for display control to work." ;;
        *) sudo apt-get update && sudo apt-get install -y "$pkg" \
               && print_green "${pkg} installed" ;;
    esac
}

# Generic fallback: ddcutil over DDC/CI. Needs the i2c-dev module and i2c group
# membership (mirrors the manual steps in docs/configuration.html).
setup_ddcutil() {
    print_info "No native backend detected — ddcutil (DDC/CI over i2c) is the fallback"
    ask "Install ddcutil and configure i2c access? [Y/n] "
    read yn
    printf "\n"
    case $yn in
        [Nn]*) print_yellow "Skipped — for manual setup see https://masoko.net/rpi-mqtt-monitor/configuration.html#display-control"
               return ;;
    esac
    sudo apt-get update && sudo apt-get install -y ddcutil
    echo i2c-dev | sudo tee /etc/modules-load.d/i2c-dev.conf >/dev/null
    sudo modprobe i2c-dev
    sudo usermod -aG i2c "$(whoami)"
    print_green "ddcutil installed and $(whoami) added to the i2c group"
    print_yellow "Log out/in (or reboot) for i2c group membership to take effect."
    print_yellow "Enable DDC/CI in your monitor's OSD menu, then verify with: ddcutil detect"
}

# Enable all GPU sensor flags for a vendor in config.py (intel|nvidia|amd).
enable_gpu_flags() {
    local vendor="$1"
    case "$vendor" in
        intel) for m in render video freq power; do sed -i "s/intel_gpu_${m} = False/intel_gpu_${m} = True/" src/config.py; done ;;
        nvidia) for m in util mem freq power temp; do sed -i "s/nvidia_gpu_${m} = False/nvidia_gpu_${m} = True/" src/config.py; done ;;
        amd) for m in util mem freq power temp; do sed -i "s/amd_gpu_${m} = False/amd_gpu_${m} = True/" src/config.py; done ;;
    esac
}

# Optional GPU monitoring. Autodetects the GPU vendor and prompts to enable the matching
# sensors. Intel uses intel_gpu_top (needs root → systemd service); NVIDIA uses the pynvml
# Python library and AMD reads sysfs, neither of which needs root.
configure_gpu() {
    local gpus="" has_intel=0 has_nvidia=0 has_amd=0
    command -v lspci >/dev/null 2>&1 && gpus=$(lspci 2>/dev/null | grep -Ei 'vga|3d|display' || true)

    echo "$gpus" | grep -qi 'intel' && has_intel=1
    { echo "$gpus" | grep -qi 'nvidia' || command -v nvidia-smi >/dev/null 2>&1; } && has_nvidia=1
    { echo "$gpus" | grep -Eqi 'amd|ati|radeon' \
        || ls /sys/class/drm/card*/device/driver 2>/dev/null | xargs -r -n1 readlink 2>/dev/null | grep -q amdgpu; } && has_amd=1

    if [ "$has_intel" = 0 ] && [ "$has_nvidia" = 0 ] && [ "$has_amd" = 0 ]; then
        print_info "No GPU autodetected."
        printf "  ${CYAN}[1]${R}  Intel\n  ${CYAN}[2]${R}  NVIDIA\n  ${CYAN}[3]${R}  AMD\n  ${CYAN}[4]${R}  None ${CYAN}(default)${R}\n\n"
        ask "Configure GPU monitoring manually? [1-4]: "
        read manual
        printf "\n"
        case $manual in
            1) has_intel=1 ;;
            2) has_nvidia=1 ;;
            3) has_amd=1 ;;
            *) return ;;
        esac
    fi

    if [ "$has_intel" = 1 ]; then
        print_green "Intel GPU detected."
        ask "Enable Intel GPU monitoring (installs intel-gpu-tools)? [y/N] "
        read yn
        printf "\n"
        if [[ "$yn" =~ ^([yY][eE][sS]|[yY])$ ]]; then
            print_info "Installing Intel GPU tools..."
            sudo apt-get update && sudo apt-get install -y intel-media-va-driver-non-free vainfo intel-gpu-tools
            enable_gpu_flags intel
            service_recommended=1
            print_green "Intel GPU monitoring enabled"
            print_yellow "intel_gpu_top needs root — run as the systemd service for GPU sensors to report."
        fi
    fi

    if [ "$has_nvidia" = 1 ]; then
        print_green "NVIDIA GPU detected."
        ask "Enable NVIDIA GPU monitoring (installs the pynvml Python library)? [y/N] "
        read yn
        printf "\n"
        if [[ "$yn" =~ ^([yY][eE][sS]|[yY])$ ]]; then
            print_info "Installing pynvml (nvidia-ml-py)..."
            rpi_mon_env/bin/pip install nvidia-ml-py
            command -v nvidia-smi >/dev/null 2>&1 || print_yellow "nvidia-smi not found — install the NVIDIA driver for GPU sensors to report."
            enable_gpu_flags nvidia
            print_green "NVIDIA GPU monitoring enabled"
        fi
    fi

    if [ "$has_amd" = 1 ]; then
        print_green "AMD GPU detected."
        ask "Enable AMD GPU monitoring (reads sysfs, no extra packages)? [y/N] "
        read yn
        printf "\n"
        if [[ "$yn" =~ ^([yY][eE][sS]|[yY])$ ]]; then
            enable_gpu_flags amd
            print_green "AMD GPU monitoring enabled"
        fi
    fi
}

configure_ip_sensors() {
    ask "Enable local IP address sensors (IPv4/IPv6)? [y/N] "
    read yn
    printf "\n"
    if [[ "$yn" =~ ^([yY][eE][sS]|[yY])$ ]]; then
        sed -i "s/local_ipv4 = False/local_ipv4 = True/" src/config.py
        sed -i "s/local_ipv6 = False/local_ipv6 = True/" src/config.py
        print_green "Local IP sensors enabled"
    fi

    ask "Enable external (public) IP sensors via api.ipify.org? [y/N] "
    read yn
    printf "\n"
    if [[ "$yn" =~ ^([yY][eE][sS]|[yY])$ ]]; then
        sed -i "s/external_ipv4 = False/external_ipv4 = True/" src/config.py
        sed -i "s/external_ipv6 = False/external_ipv6 = True/" src/config.py
        print_green "External IP sensors enabled"
    fi
}

configure_iperf3() {
    ask "Enable a LAN throughput test with iperf3 (needs 'iperf3 -s' on the target)? [y/N] "
    read yn
    printf "\n"
    [[ "$yn" =~ ^([yY][eE][sS]|[yY])$ ]] || return

    local host name
    ask "iperf3 server address (e.g. your Home Assistant host IP): "
    read host
    printf "\n"
    if ! [[ "$host" =~ ^[A-Za-z0-9.:_-]+$ ]]; then
        print_yellow "Invalid address — skipping iperf3 setup."
        return
    fi
    ask "Name for this target (default: HA): "
    read name
    printf "\n"
    [ -z "$name" ] && name="HA"
    if ! [[ "$name" =~ ^[A-Za-z0-9\ _-]+$ ]]; then
        print_yellow "Invalid name (use letters, digits, spaces, - or _) — using HA."
        name="HA"
    fi

    if ! command -v iperf3 >/dev/null 2>&1; then
        print_info "Installing iperf3..."
        # noninteractive: don't ask whether to start an iperf3 server on this host
        sudo apt-get update && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y iperf3
    fi

    sed -i "/^# Seconds between iperf3 tests/i iperf3_targets = [{'name': '${name}', 'host': '${host}'}]" src/config.py
    print_green "LAN throughput test against ${host} enabled (every hour, see iperf3_interval)"
}

configure_storage() {
    # Detect non-rotational disks (NVMe and SATA SSDs); skip virtual devices.
    local ssds="" name
    for block in /sys/block/*; do
        name=$(basename "$block")
        case "$name" in loop*|ram*|zram*) continue ;; esac
        [ -r "$block/queue/rotational" ] || continue
        if [ "$(cat "$block/queue/rotational")" = "0" ]; then
            ssds="${ssds:+$ssds }$name"
        fi
    done

    [ -z "$ssds" ] && return

    print_green "SSD(s) detected: $ssds"
    ask "Enable SSD health monitoring (installs smartmontools)? [y/N] "
    read yn
    printf "\n"
    [[ "$yn" =~ ^([yY][eE][sS]|[yY])$ ]] || return

    if ! command -v smartctl >/dev/null 2>&1; then
        print_info "Installing smartmontools..."
        sudo apt-get update && sudo apt-get install -y smartmontools
    fi

    sed -i "s/ssd_health = False/ssd_health = True/" src/config.py

    # smartctl needs root; add a passwordless sudoers entry so cron mode also works.
    local smartctl_path sudoers_file="/etc/sudoers.d/rpi-mqtt-monitor-smartctl"
    smartctl_path=$(command -v smartctl)
    if [ -n "$smartctl_path" ]; then
        echo "${user} ALL=(root) NOPASSWD: ${smartctl_path}" | sudo tee "$sudoers_file" >/dev/null
        sudo chmod 0440 "$sudoers_file"
        if sudo visudo -cf "$sudoers_file" >/dev/null 2>&1; then
            print_green "Passwordless sudoers entry for smartctl added"
        else
            sudo rm -f "$sudoers_file"
            print_yellow "Could not validate sudoers entry — removed it. smartctl will only work in service mode."
        fi
    fi

    service_recommended=1
    print_green "SSD health monitoring enabled"
    print_yellow "smartctl needs root — run as the systemd service, or rely on the sudoers entry just added for cron mode."
}

hass_api_configuration() {
    printm "Home Assistant API Settings"

    ask "Home Assistant API URL (default: http://localhost:8123): "
    read -r HA_URL
    if [ -z "$HA_URL" ]; then HA_URL="http://localhost:8123"; fi
    set_config_text hass_host "$HA_URL"

    ask "Home Assistant API token: "
    read -r HA_TOKEN
    printf "\n"
    set_config_text hass_token "$HA_TOKEN"
    hass_api=" --hass_api"
    finish_message="Home Assistant API"
}

# Set the connection mode from a config.py that is kept: the API if the current service
# or cron job uses it, or if only the API is configured.
detect_connection() {
    hass_api=""
    finish_message="MQTT broker"
    if grep -qs -e '--hass_api' "$SERVICE_FILE" \
        || crontab -l 2>/dev/null | grep 'rpi-cpu2mqtt.py' | grep -q -e '--hass_api' \
        || { grep -q '^mqtt_host = .ip address or host.' src/config.py \
             && ! grep -q '^hass_host = .your_hass_host.' src/config.py; }; then
        hass_api=" --hass_api"
        finish_message="Home Assistant API"
    fi
    print_info "Keeping src/config.py (sends to your ${finish_message})"
}

update_config() {
    if [ -f src/config.py ]; then
        ask "src/config.py already exists. Replace it? [y/N] "
        read yn
        printf "\n"
        case $yn in
            [Yy]*) ;;
            *) detect_connection; return ;;
        esac
    fi

    print_green "Copying config.py.example to config.py"
    cp src/config.py.example src/config.py

    user=$(whoami)
    sed -i "s/os_user_to_be_replaced/${user}/" src/config.py

    printf "\n"
    printf "  ${BOLD}Select connection type:${R}\n"
    printf "  ${CYAN}[1]${R}  Home Assistant API\n"
    printf "  ${CYAN}[2]${R}  MQTT  ${CYAN}(default)${R}\n\n"
    ask "Your choice [1 or 2]: "
    read choice
    printf "\n"

    case $choice in
        1)  hass_api_configuration ;;
        2|"") mqtt_configuration ;;
        *)  print_yellow "Invalid choice — defaulting to MQTT."
            mqtt_configuration ;;
    esac

    configure_gpu
    configure_storage
    configure_ip_sensors
    configure_iperf3

    print_green "config.py updated with provided settings"

    # Only the tag: the update check compares it with the newest one.
    local_version=$(git describe --tags --abbrev=0 2>/dev/null || echo "")
    if [ -n "$local_version" ]; then
        sed -i "s/^version = .*/version = '${local_version}'/" src/config.py
    fi
}

# ── Scheduling ────────────────────────────────────────────────
# Tell the script how often it runs. Sensors expire in Home Assistant after three times
# this interval, so it must match in cron mode too.
set_interval() {
    [[ "$1" =~ ^[0-9]+$ ]] || return
    sed -i -E "s/^service_sleep_time = [0-9]+/service_sleep_time = $((10#$1))/" src/config.py
}

# Print the crontab schedule for an interval in minutes. Cron can only repeat every 1-59
# minutes or every whole number of hours (up to a day); fails for anything else.
cron_schedule() {
    [[ "$1" =~ ^[0-9]{1,4}$ ]] || return 1
    local min=$(( 10#$1 ))
    if (( min >= 1 && min <= 59 )); then echo "*/${min} * * * *"
    elif (( min == 1440 )); then echo "0 0 * * *"
    elif (( min >= 60 && min < 1440 && min % 60 == 0 )); then echo "0 */$(( min / 60 )) * * *"
    else return 1
    fi
}

set_cron() {
    printm "Setting up cron job"
    cwd=$(pwd)
    crontab -l 2>/dev/null > tempcron
    if grep -q rpi-cpu2mqtt.py tempcron; then
        cronfound=$(grep rpi-cpu2mqtt.py tempcron)
        print_warn "A cron job for rpi-cpu2mqtt.py already exists — skipping."
        print_warn "To recreate it, remove the entry below and re-run the installer:"
        printf "\n     ${CYAN}%s${R}\n\n" "${cronfound}"
    else
        local schedule
        while true; do
            ask "How often should the script run? (minutes, default: 2): "
            read -r MIN || MIN=2
            printf "\n"
            if [ -z "$MIN" ]; then MIN=2; fi
            if schedule=$(cron_schedule "$MIN"); then break; fi
            print_yellow "Please enter 1 to 59 minutes, or whole hours up to a day (60, 120, ... 1440)."
        done
        MIN=$(( 10#$MIN ))
        local entry="${schedule} cd ${cwd}; ${python} ${cwd}/src/rpi-cpu2mqtt.py${hass_api}"
        print_info "Adding to crontab: ${entry}"
        echo "$entry" >> tempcron
        crontab tempcron
        set_interval $(( MIN * 60 ))
        print_green "Cron job created (runs every ${MIN} minute(s))"
    fi
    rm -f tempcron
}

set_service() {
    printm "Setting up systemd service"

    if [ -f /etc/systemd/system/rpi-mqtt-monitor.service ]; then
        ask "Service file already exists. Replace it? [y/N] "
        read yn
        printf "\n"
        case $yn in
            [Yy]*) sudo rm /etc/systemd/system/rpi-mqtt-monitor.service ;;
            *) return ;;
        esac
    fi

    ask "How often should the script run? (seconds, default: 120): "
    read MIN
    printf "\n"
    if [ -z "$MIN" ]; then MIN=120; fi
    set_interval "$MIN"

    cwd=$(pwd)
    user=$(whoami)
    exec_start="${python} ${cwd}/src/rpi-cpu2mqtt.py --service${hass_api}"
    print_info "Installing service file..."
    sudo cp "${cwd}/rpi-mqtt-monitor.service" /etc/systemd/system/
    sudo sed -i "s|WorkingDirectory=.*|WorkingDirectory=${cwd}|" /etc/systemd/system/rpi-mqtt-monitor.service
    sudo sed -i "s|User=YOUR_USER|User=root|" /etc/systemd/system/rpi-mqtt-monitor.service
    sudo sed -i "s|ExecStart=.*|ExecStart=${exec_start}|" /etc/systemd/system/rpi-mqtt-monitor.service
    home_dir=$(eval echo ~"$user")
    sudo sed -i "s|Environment=\"HOME=/home/username\"|Environment=\"HOME=${home_dir}\"|" /etc/systemd/system/rpi-mqtt-monitor.service
    sudo systemctl daemon-reload
    sudo systemctl enable rpi-mqtt-monitor.service
    sudo systemctl start rpi-mqtt-monitor.service
    sudo service rpi-mqtt-monitor restart
    print_green "Service enabled and started (interval: ${MIN}s)"
    git config --global --add safe.directory "${cwd}"
    # The service runs as root (set above); root's git needs the repo marked as a
    # safe directory too, otherwise version checks and the update button fail with
    # a 'dubious ownership' error on the user-owned repo.
    sudo git config --global --add safe.directory "${cwd}"
}

# ── Shortcut ──────────────────────────────────────────────────
create_shortcut() {
    printm "Creating command shortcut"
    cwd=$(pwd)

    if [ ! -d "/usr/local/bin" ]; then
        sudo mkdir -p /usr/local/bin
        print_green "/usr/local/bin created"
    fi

    echo "${python} ${cwd}/src/rpi-cpu2mqtt.py \$@" > rpi-mqtt-monitor
    sudo mv rpi-mqtt-monitor /usr/local/bin/
    sudo chmod +x /usr/local/bin/rpi-mqtt-monitor
    print_green "Shortcut installed: rpi-mqtt-monitor"
}

# ── Main ──────────────────────────────────────────────────────
main() {
    printf "\n${BCYAN}╔${LINE_D}╗${R}\n"
    printf "${BCYAN}║${R}${BOLD}%s${R}${BCYAN}║${R}\n" \
        "$(_center 'Installing rpi-mqtt-monitor' $W)"
    printf "${BCYAN}╚${LINE_D}╝${R}\n\n"

    printm "Checking prerequisites"
    find_python
    check_and_install_pip
    create_venv
    install_requirements
    update_config
    create_shortcut

    printf "\n"
    if [ "$service_recommended" = "1" ]; then
        print_info "Display control and the sleep state sensor need the systemd service (cron cannot)."
    fi
    printf "  ${BOLD}Select scheduling method:${R}\n"
    printf "  ${CYAN}[c]${R}  Cron job\n"
    if [ "$service_recommended" = "1" ]; then
        printf "  ${CYAN}[s]${R}  Systemd service  ${CYAN}(recommended)${R}\n\n"
    else
        printf "  ${CYAN}[s]${R}  Systemd service\n\n"
    fi
    while true; do
        ask "Your choice [c or s]: "
        read cs
        printf "\n"
        case $cs in
            [Cc]*) set_cron; break ;;
            [Ss]*) set_service; break ;;
            "") if [ "$service_recommended" = "1" ]; then set_service; break;
                else print_yellow "Please enter c for cron or s for service."; fi ;;
            *) print_yellow "Please enter c for cron or s for service." ;;
        esac
    done

    printf "\n${BCYAN}╔${LINE_D}╗${R}\n"
    printf "${BCYAN}║${R}${BOLD}%s${R}${BCYAN}║${R}\n" \
        "$(_center 'Installation Complete' $W)"
    printf "${BCYAN}╠${LINE_D}╣${R}\n"
    _bline "rpi-mqtt-monitor is running and sending data to"
    _bline "your ${finish_message}."
    printf "${BCYAN}║${R}%62s${BCYAN}║${R}\n" ""
    _bline "Run  rpi-mqtt-monitor -h  to see all available options."
    _bline "Run  rpi-mqtt-monitor --config  to change settings later."
    printf "${BCYAN}║${R}%62s${BCYAN}║${R}\n" ""
    printf "${BCYAN}╚${LINE_D}╝${R}\n\n"
}

main
