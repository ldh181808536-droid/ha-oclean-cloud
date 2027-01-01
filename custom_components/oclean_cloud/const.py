"""Constants for the Oclean Cloud integration."""

DOMAIN = "oclean_cloud"

BASE_URL = "https://careapi.oclean.com/"
APP_VERSION = "5.0.9"

API_LOGIN = "Romap/v1/User/SignInByPassword"
API_REFRESH = "Romap/v1/User/RefreshAccessToken"
API_INIT_USER = "Romap/v1/User/InitUser"
API_USER_CENTER = "Romap/v1/User/GetUserCenter"
API_FAMILY_SPACE = "Romap/v1/UserDeviceContoller/GetFamilySpace"
API_BRUSH_DATA = "Romap/v1/UserDeviceContoller/GetBrushData"
API_BRUSH_HEAD = "Romap/v1/UserDeviceContoller/GetBrushHead"
API_WASH_HEAD_INFO = "Romap/v1/UserDeviceContoller/GetWashHeadInfo"
API_CHECK_INFO = "mall/v1/CheckIn/GetCheckInfo"
API_CHECK_IN = "mall/v1/CheckIn/CheckIn"
API_POINT_DETAILS = "mall/v1/Point/GetPointDetails"

CONF_PHONE = "phone"
CONF_PASSWORD = "password"
CONF_GROUP_ID = "group_id"
CONF_DEVICE_MAC = "device_mac"
CONF_DEVICE_NAME = "device_name"
CONF_IS_GROUP_LEAD = "is_group_lead"

CONF_ACCESS_TOKEN = "access_token"
CONF_REFRESH_TOKEN = "refresh_token"

DEFAULT_SCAN_INTERVAL = 300  # seconds

# Oclean recommends replacing the brush head every 90 days
BRUSH_HEAD_LIFE_DAYS = 90
BRUSH_HEAD_LIFE_USES = 180

EVENT_BRUSH_RECORD = "oclean_cloud_brush_record"
EVENT_CHECK_IN = "oclean_cloud_check_in"

CONF_AUTO_CHECK_IN = "auto_check_in"
DEFAULT_AUTO_CHECK_IN = True
