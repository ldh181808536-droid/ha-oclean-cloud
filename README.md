# Oclean Cloud for Home Assistant

把欧可林（Oclean）电动牙刷接入 Home Assistant。走**官方云端 API**，不依赖蓝牙网关，
适合 X Pro 20（`OCLEANX20`，Wi-Fi + 蓝牙）等会通过 Wi-Fi 自动上传刷牙记录的型号。

## 功能

- 最近一次刷牙时间 / 评分 / 时长 / 清洁度（评分与近 7 日均分按「分」显示，不再显示成百分比）
- 今日刷牙次数、今日刷牙总时长、今天是否已刷牙
- 近 7 日均分与每日趋势（来自欧可林家庭空间）
- 刷头已用天数、使用次数、剩余天数、是否该更换
- 每次产生新刷牙记录时触发事件 `oclean_cloud_brush_record`，可直接用于自动化推送
- 每日自动签到领积分：积分余额、连续签到天数、本周期已签到天数、今日签到可得积分、上次签到获得积分、今天是否已签到，以及「立即签到」按钮；每次签到成功触发事件 `oclean_cloud_check_in`
- 积分任务自动领取：轮询时检查任务列表，发现「可领取」（state=1）的任务自动调用领取接口；提供「可领取任务数」「今日已领任务」「今日任务积分」「有可领取积分任务」实体和「立即领取任务」按钮，领取成功触发事件 `oclean_cloud_task_claim`；今日任务领取记录取自云端积分明细，HA 重启后仍能保留当天已领任务数和积分
- 积分过期提醒：读取 7 天内即将过期的积分（`即将过期积分`、`最近过期时间`、`最近过期积分`、`有积分即将过期`），有即将过期积分时在 HA 持久化通知里提示一次（内容变化才更新）

## 安装

### 方式一：HACS 自定义仓库（推荐）

1. HACS → 右上角菜单 → 自定义仓库
2. 仓库地址：`https://github.com/ldh181808536-droid/ha-oclean-cloud`，类别选“集成”
3. 搜索 Oclean Cloud 并下载，然后重启 Home Assistant

### 方式二：手动

把 `custom_components/oclean_cloud` 整个目录复制到 HA 的 `/config/custom_components/` 下，重启。

## 配置

设置 → 设备与服务 → 添加集成 → 搜索 “Oclean Cloud”：

1. 输入 Oclean App 的登录手机号和密码（只保存在本地 HA 的配置条目里）
2. 从下拉列表里选择你的牙刷所在的分组（分组即欧可林家庭空间中的成员/设备槽位，
   括号里显示 7 日均分，便于辨认）

轮询间隔不固定：每次刷新后在 1~2 小时之间随机取值（减少云端请求频率）；选项里可以开关「每日自动签到」和「自动领取积分任务」（默认都开启）。

## 数据来源与限制

- 云端只保存**刷牙记录**类数据：评分、时长、清洁度、四区段时长、压力分布等。
- 电量、当前工作模式、实时状态属于蓝牙本地特征值，云端不提供，因此本集成不包含这些实体；
  如需电量/实时模式，请另行使用蓝牙（HA 需要蓝牙适配器或 ESPHome 蓝牙代理）。
- Access Token 失效（业务码 4003）时会自动刷新，刷新失败会用保存的账号密码重新登录。

## 签到接口说明

从 Oclean App 反编译得到的签到接口（`careapi.oclean.com`，需 Bearer token）：

| 接口 | 方法 | 说明 |
| --- | --- | --- |
| `mall/v1/CheckIn/GetCheckInfo` | GET | 签到日历：`isTodayCheckIn`、`dateNowIndex`、`counterCheckIn`、`spendPoints`、`canGetPoints`、`checkInInfos[{date,isChecked}]` |
| `mall/v1/CheckIn/CheckIn` | POST | body `{"checkType":0,"whichDay":dateNowIndex}`；`checkType=0` 今日签到，`1` 为补签（消耗积分） |
| `mall/v1/Point/GetPointDetails` | GET | `pageStart=1&pageSize=20`，返回 `userPoints` 积分余额与按日分组的 `details.items[{date,details}]` 积分明细（用于今日任务奖励/签到奖励统计） |
| `Romap/v1/AppTask/GetTaskList` | GET | 任务列表 `taskList[]`，`state`：0=已领取 1=可领取 2=去完成 3=未完成，`rewardNum` 为奖励积分 |
| `mall/v3/AppTask/GetTaskWords` | POST | 领取任务奖励，body `{"taskId": "<任务id>"}`（App 点「领取」调用的就是它） |
| `mall/v1/Point/GetBeDuePoints` | GET | `pageStart=1&pageSize=20&days=7`，返回 `items[{expirationTime,points}]` 即将过期积分 |

集成在每次轮询时读取签到日历，当天未签且开启「每日自动签到」时会自动调用签到接口；
失败后 1 小时再重试，成功后不再重复调用。`whichDay` 取 `GetCheckInfo` 返回的 `dateNowIndex`
（与 App 首页自动签到时用的 `weekday-1` 一致，周一=0 … 周日=6）。

## 事件

```yaml
trigger:
  - platform: event
    event_type: oclean_cloud_brush_record
action:
  - service: persistent_notification.create
    data:
      title: 刷牙完成
      message: >
        {{ trigger.event.data.device_name }}
        评分 {{ trigger.event.data.score }}
        时长 {{ trigger.event.data.duration_min }} 分钟
```

## 免责声明

本项目使用欧可林 App 的私有接口，非官方支持；接口如有变更可能失效。
请仅用于自己账号下的设备。
