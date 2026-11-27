# shellcheck shell=sh
# Login shells on the seat, on a boot where the display only came up drawn in
# software (big-driver-manager-cli gpu display-check or display-failed), take
# Mesa's software settings: greetd starts its login screen and the sessions
# after it through one. SSH logins and scripts have no XDG_SEAT.
if [ -n "${XDG_SEAT-}" ] && [ -r /run/big-driver-manager/safe-video.env ]; then
	while IFS= read -r setting; do
		# Each line is NAME=value, exported as it is.
		# shellcheck disable=SC2163
		case $setting in
		'' | '#'*) ;;
		*) export "$setting" ;;
		esac
	done </run/big-driver-manager/safe-video.env
	unset setting
fi
