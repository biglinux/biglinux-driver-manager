# shellcheck shell=sh
# Login shells on the seat take this boot's video settings: Mesa's software
# settings when the display only came up drawn in software
# (big-driver-manager-cli gpu display-check or display-failed), and NVIDIA's
# Vulkan driver hidden when no GPU is on the nvidia module (gpu boot, or
# nouveau taking over later). greetd starts its login screen and the sessions
# after it through one. SSH logins and scripts have no XDG_SEAT.
if [ -n "${XDG_SEAT-}" ]; then
	for settings in /run/big-driver-manager/safe-video.env /run/big-driver-manager/nvidia-vulkan.env; do
		[ -r "$settings" ] || continue
		while IFS= read -r setting; do
			# Each line is NAME=value, exported as it is.
			# shellcheck disable=SC2163
			case $setting in
			'' | '#'*) ;;
			*) export "$setting" ;;
			esac
		done <"$settings"
	done
	unset settings setting
fi
