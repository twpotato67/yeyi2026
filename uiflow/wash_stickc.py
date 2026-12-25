# 雨傘清洗機台主程式 - UIFlow 1 (MicroPython)
# 主控：M5StickC PLUS SE（K016-P-SE）    擴充：M5Stack 8Servos HAT v1.1（U076-B，STM32，I2C 位址 0x36）
# 流程（照白板設計，與網站 3D 動畫一致）：
#   放入雨具 -> 超音波清洗 -> 抖動甩水（上下兩層橫桿各轉 360°）-> 風扇吹乾 -> 捲起 -> 完成
#
# 按鍵：A（正面大鍵）開始 / 完成後再按一次回待機    B（側邊鍵）緊急停止（所有馬達、風扇、超音波立刻關）
# (螢幕用英文顯示)
#
# ===== 接線（先看這裡）=====
# 8Servos HAT 插在 StickC 頂端的 HAT 排針，I2C 走 G0(SDA) / G26(SCL)。
#   通道 0：上層橫桿（360° 連續旋轉伺服）      通道 1：下層橫桿（360° 連續旋轉伺服）
#   通道 2：升降（角度伺服，把雨具降進水槽 / 提起）  通道 3：抖動（角度伺服，小角度快速來回）
#   通道 4：捲起（360° 連續旋轉伺服）
# 風扇、超音波清洗器是「開關」負載，8Servos HAT 不能驅動，要走繼電器模組：
#   風扇繼電器訊號 -> Grove 孔 G33     超音波繼電器訊號 -> Grove 孔 G32
#   （繼電器高電位吸合；若你的繼電器是低電位吸合，把 RELAY_ACTIVE_HIGH 改成 False）
# 供電：8Servos HAT 用它自己的電池（最大 4.2V 1.3A，8 顆同時轉就吃不消，本程式一次最多轉 3 顆）。
#       風扇 5V、超音波器另接電源，只和 StickC 共地。
# 8Servos HAT 的暫存器格式依 M5 官方驅動：角度 0x00+通道、脈寬 0x10+2*通道（2 位元組，高位在前）、伺服電源 0x30。
# 第一次上機請先把 TEST_MODE 設成 True，確認每個通道動的是對的馬達、方向對不對。

from m5stack import *
from m5ui import *
from uiflow import *
from machine import I2C, Pin
import time

setScreenColor(0x000000)

# ================= 設定值（要調整就改這裡）=================
TEST_MODE = False          # True：A 切換通道、B 轉一下該通道（接線測試用），不跑流程

SERVO_ADDR = 0x36
CH_BAR_TOP, CH_BAR_LOW, CH_LIFT, CH_SHAKE, CH_ROLL = 0, 1, 2, 3, 4

STOP_US = 1500             # 360° 伺服的停止點（us）；馬達停不住就微調（例如 1490 / 1510）
SPIN_US = 400              # 離停止點多遠 = 轉多快；越大越快，最大約 1000（脈寬 500~2500us）
LIFT_UP_DEG, LIFT_DOWN_DEG = 20, 120    # 升降角度：提起 / 降進水槽
SHAKE_CENTER_DEG, SHAKE_SWING_DEG = 90, 25   # 抖動中心角度與擺幅

# 各階段秒數（網站 3D 動畫是 2 / 4 / 3 / 4 / 2 秒，這裡可以改長一點）
T_INSERT, T_WASH, T_SHAKE, T_DRY, T_ROLL = 3, 20, 8, 25, 6

FAN_PIN, ULTRA_PIN = 33, 32
RELAY_ACTIVE_HIGH = True

# ================= 硬體 =================
def make_i2c():
    for build in (
        lambda: I2C(0, scl=Pin(26), sda=Pin(0), freq=100000),
        lambda: I2C(scl=Pin(26), sda=Pin(0), freq=100000),
        lambda: I2C(sda=0, scl=26, freq=100000),
    ):
        try:
            return build()
        except Exception:
            pass
    raise OSError('I2C init failed')

i2c = make_i2c()
fan = Pin(FAN_PIN, Pin.OUT)
ultra = Pin(ULTRA_PIN, Pin.OUT)

def relay(pin, on):
    pin.value(1 if (on == RELAY_ACTIVE_HIGH) else 0)

def servo_pulse(ch, us):
    us = max(500, min(2500, int(us)))
    i2c.writeto_mem(SERVO_ADDR, 0x10 + 2 * ch, bytes([us >> 8, us & 0xFF]))

def servo_angle(ch, deg):
    i2c.writeto_mem(SERVO_ADDR, 0x00 + ch, bytes([max(0, min(180, int(deg)))]))

def spin(ch, direction=1, speed=1.0):
    servo_pulse(ch, STOP_US + direction * SPIN_US * speed)

def halt(ch):
    servo_pulse(ch, STOP_US)

def all_off():
    relay(fan, False)
    relay(ultra, False)
    for ch in (CH_BAR_TOP, CH_BAR_LOW, CH_ROLL):
        try:
            halt(ch)
        except Exception:
            pass

# ================= 螢幕 =================
def show(title, line2, color):
    lcd.clear(0x000000)
    lcd.font(lcd.FONT_DejaVu18)
    lcd.setTextColor(0xFFFFFF, 0x000000)
    lcd.print('Umbrella washer', 5, 8)
    lcd.font(lcd.FONT_DejaVu24)
    lcd.setTextColor(color, 0x000000)
    lcd.print(title, 5, 60)
    lcd.font(lcd.FONT_DejaVu18)
    lcd.setTextColor(0xAAAAAA, 0x000000)
    lcd.print(line2, 5, 110)
    lcd.print('A:start  B:STOP', 5, 210)

stop_flag = False

def on_b():
    global stop_flag
    stop_flag = True
    all_off()

btnB.wasPressed(on_b)

def wait(sec, label, color):
    """等 sec 秒，每 0.1 秒檢查一次緊急停止；回傳 True 代表被停止。"""
    end = time.ticks_add(time.ticks_ms(), int(sec * 1000))
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        if stop_flag:
            return True
        left = time.ticks_diff(end, time.ticks_ms()) // 1000 + 1
        show(label, '%d s left' % left, color)
        time.sleep_ms(200)
    return stop_flag

# ================= 流程 =================
def run_cycle():
    # 1. 放入：升降先放到提起位置，橫桿停住
    show('INSERT', 'hang the item', 0xE2E8F0)
    servo_angle(CH_LIFT, LIFT_UP_DEG)
    if wait(T_INSERT, 'INSERT', 0xE2E8F0): return False

    # 2. 超音波清洗：降進水槽，超音波開，橫桿慢轉讓雨具均勻受洗
    servo_angle(CH_LIFT, LIFT_DOWN_DEG)
    relay(ultra, True)
    spin(CH_BAR_LOW, 1, 0.35)
    if wait(T_WASH, 'ULTRASONIC', 0x38BDF8): return False
    relay(ultra, False)

    # 3. 抖動甩水：提起，上下兩層橫桿反向各轉 360°，同時小角度快速抖動
    servo_angle(CH_LIFT, LIFT_UP_DEG)
    spin(CH_BAR_LOW, 1, 1.0)
    spin(CH_BAR_TOP, -1, 1.0)
    end = time.ticks_add(time.ticks_ms(), T_SHAKE * 1000)
    flip = 1
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        if stop_flag: return False
        servo_angle(CH_SHAKE, SHAKE_CENTER_DEG + flip * SHAKE_SWING_DEG)
        flip = -flip
        show('SHAKE', '%d s left' % (time.ticks_diff(end, time.ticks_ms()) // 1000 + 1), 0xA78BFA)
        time.sleep_ms(120)
    servo_angle(CH_SHAKE, SHAKE_CENTER_DEG)

    # 4. 風扇吹乾：橫桿放慢，風扇開
    spin(CH_BAR_LOW, 1, 0.3)
    spin(CH_BAR_TOP, -1, 0.2)
    relay(fan, True)
    if wait(T_DRY, 'DRYING', 0xFB923C): return False
    relay(fan, False)
    halt(CH_BAR_LOW)
    halt(CH_BAR_TOP)

    # 5. 捲起
    spin(CH_ROLL, 1, 0.6)
    if wait(T_ROLL, 'ROLL UP', 0xFACC15): return False
    halt(CH_ROLL)
    return True

# ================= 測試模式 =================
def test_loop():
    ch = 0
    show('TEST ch%d' % ch, 'A:next  B:spin', 0xFFFFFF)
    state = {'ch': 0, 'next': False, 'go': False}
    btnA.wasPressed(lambda: state.update(next=True))
    btnB.wasPressed(lambda: state.update(go=True))
    while True:
        if state['next']:
            state['next'] = False
            state['ch'] = (state['ch'] + 1) % 8
            show('TEST ch%d' % state['ch'], 'A:next  B:spin', 0xFFFFFF)
        if state['go']:
            state['go'] = False
            c = state['ch']
            spin(c, 1, 0.5)          # 連續旋轉伺服會轉；角度伺服請看會不會動
            servo_angle(c, 60)
            time.sleep(1.2)
            halt(c)
            servo_angle(c, 120)
            time.sleep(1.2)
            halt(c)
        time.sleep_ms(50)

# ================= 主迴圈 =================
try:
    i2c.readfrom_mem(SERVO_ADDR, 0x00, 1)
except Exception:
    show('No 8Servos', 'HAT @0x36?', 0xFF0000)
    while True:
        time.sleep(1)

all_off()
i2c.writeto_mem(SERVO_ADDR, 0x30, b'\x01')   # 打開伺服電源（不開的話馬達不會動）
if TEST_MODE:
    test_loop()

start_flag = False
btnA.wasPressed(lambda: globals().update(start_flag=True))

while True:
    show('READY', 'press A', 0x22C55E)
    while not start_flag:
        time.sleep_ms(50)
    start_flag = False
    stop_flag = False
    ok = run_cycle()
    all_off()
    if ok:
        show('DONE', 'take it out', 0x22C55E)
        time.sleep(5)
    else:
        show('STOPPED', 'check, then A', 0xFF0000)
        time.sleep(3)
    stop_flag = False
