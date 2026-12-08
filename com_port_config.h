/**
 * @file    com_port_config.h
 * @brief   POLAR-RM 自定义终端串口（COM 口）宏定义配置文件。
 *
 * 使用说明：
 * 1. 直接修改下方 #define 宏定义后重启客户端即可生效，无需修改 Python 代码或 JSON。
 * 2. POLAR_COM_HEADER_OVERRIDE 设为 1 时，客户端启动会自动用本头文件宏定义覆盖对应 COM 口；
 *    设为 0 时，保留客户端界面与 user_data/configs/default.json 中的设置。
 * 3. POLAR_LEGACY_VIDEO_COM_PORT 可填写具体串口（如 "COM15"），
 *    也可填写 "Auto" 按大疆旧图传接收端 VID/PID (2CA3:001F) 自动发现。
 */
#ifndef POLAR_COM_PORT_CONFIG_H
#define POLAR_COM_PORT_CONFIG_H

/* 1 = 启动时按下方宏定义覆盖串口配置；0 = 不覆盖，完全按客户端保存配置 */
#define POLAR_COM_HEADER_OVERRIDE        1

/* 旧图传接收端（VT12，USB 2CA3:001F）控制与自定义数据串口 */
#define POLAR_LEGACY_VIDEO_COM_PORT      "COM15"
#define POLAR_LEGACY_VIDEO_BAUDRATE      961200
#define POLAR_LEGACY_VIDEO_CHANNEL       1

/* 自定义控制器角度串口（妙板 UART7 -> RS232转TTL -> 电脑 COM13） */
#define POLAR_ANGLE_RX_COM_PORT          "COM13"
#define POLAR_ANGLE_TX_COM_PORT          "Stub"
#define POLAR_ANGLE_BAUDRATE             115200

/* 其他可选串口（未接对应设备时保持 "Stub" 或 "Auto"） */
#define POLAR_REFEREE_SERIAL_COM_PORT    "Stub"
#define POLAR_ROBOT_LINK_COM_PORT        "Stub"
#define POLAR_DT7_COM_PORT               "Auto"
#define POLAR_CC_COM_PORT                "Auto"

#endif /* POLAR_COM_PORT_CONFIG_H */
