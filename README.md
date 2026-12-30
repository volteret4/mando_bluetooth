# mando_bluetooth

Convierte una Raspberry Pi 4 en un mando a distancia Bluetooth: la tele la ve como un teclado, y tú le mandas las teclas por red desde otro equipo. También detecta qué móviles están en casa.

**[Instalación](#instalación)** · **[Uso](#uso)** · [Documentación](https://volteret4.github.io/docs/proyectos/mando_bluetooth/)

## Instalación

En la Raspberry Pi (con Debian o Raspberry Pi OS):

```bash
git clone https://github.com/volteret4/mando_bluetooth.git && cd mando_bluetooth/rpi
```

```bash
sudo bash setup.sh
```

`setup.sh` instala BlueZ y cambia la configuración del servicio Bluetooth del sistema.

Para la detección de presencia (opcional), copia el ejemplo y pon las direcciones de tus móviles:

```bash
cp presence_config.json.example presence_config.json
```

## Uso

Arranca el servidor en la Raspberry Pi:

```bash
sudo python3 bt_hid_server.py
```

En la tele, busca dispositivos Bluetooth y empareja «RPi-BT-Keyboard». Después, desde otro equipo con el repo clonado:

```bash
python3 beelink/client.py IP_DE_LA_RASPBERRY
```

Escribe `up`, `down`, `enter`, `back`, `play`, `volup`… Si la tele muestra un código, envíalo con `pin:123456`. También admite JSON, para automatizar:

```bash
echo '{"action":"key","key":"ENTER"}' | python3 beelink/client.py IP_DE_LA_RASPBERRY
```

El puerto 5555 no pide contraseña: úsalo solo en tu red local.
