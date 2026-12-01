tes_version="tes v16"

#v16 - Cache is moved from default of 5 seconds to 12 seconds
#v15 - Make it so that this is now also a webserver (see tes_web.py)
#v14 - pull out all credentials and secrets into cred.py
#      fix bug where grid UP messages were not going out at all
#v13 - reduced messages when grid off and charging rate changes due to clouds
#      incorporates changes in version 12b:
#      port changed from 8022 to 8023, commented out "can't connect to powerwall" notification
#      Try to get rid of the many UP messages without any DOWN messages.  Maybe because it was syncing?  Or only went down for 1 second?
#      Changed php password
#v12 - changed wording in status web page, added timeouts to all https connections
#v11 - sends status to php website every minute - running and tested by powering main breaker on 4/13/2025
#v10 - detecting internet down.  If grid down, notify() keeps trying until internet back up 3/2/2025, started again 4/13/2025 for several hours
#v9 - reduced notifications  2/2/2025  reverted to this version 3/4/2025
print("tes_version")
import pypowerwall
import time
import http.client, http.cookies, urllib, json
import os,re,sys
import io
from datetime import datetime
import cred

password=cred.password
email=cred.email
host=cred.host
cache_expire=12

timezone="America/New_York"

#credentials for webserver with php access to database
php_password=cred.php_password
php_website=cred.php_website


objs=0
pw_connected=True
pw=False
prev_battery_power=0
prev_freq=60
prev_battery_level=100
prev_grid_stat="UP" # assume it's up.  Don't notify power is up if we just started up this program
bPrev_grid_up=True  # assume it's up.  Don't notify power is up if we just started up this program
quiet_mode=False
force_grid_down_test=False   # -t1: web /data reports grid DOWN for display testing
notify_datetime=False
down_datetime=False

pypowerwall.set_debug(False)

    
def print_to_string(*args, **kwargs):
    output = io.StringIO()
    print(*args, file=output, **kwargs)
    contents = output.getvalue()
    output.close()
    return contents

def tesla_connect():
    global pw
    pw = pypowerwall.Powerwall(host,password,email,timezone,cache_expire)
    if pw:
        if not quiet_mode:
            print("Just got new api session")

#pass True or False    
def go_offgrid(b):
    global pw
    global pw_connected
    
    if not pw or not pw.is_connected():
        tesla_connect()
    
    if not pw.is_connected():
        print("can't connect to powerwall")
        return;

    pw_connected=True;
 
    #don't know how to do the next step!
    






def tesla_loop(b_send_status = False):
    global pw
    global pw_connected
    global prev_battery_power, prev_battery_level, prev_grid_stat
    global quiet_mode
    global prev_freq
    global down_datetime
    global notify_datetime
    
    if not pw or not pw.is_connected():
        tesla_connect()
    
    if not pw.is_connected():
        if pw_connected:
            pw_connected=False
            if not quiet_mode:
                print("can't connect to powerwall - waiting 20 seconds")
        time.sleep(20) #wait  - powerwall may be rebooting or network down
        return;

    pw_connected=True;

    # Some System Info
    #print("Site Name: %s - Firmware: %s - DIN: %s" % (pw.site_name(), pw.version(), pw.din()))
    if not quiet_mode:
        print("System Uptime: %s\n" % pw.uptime())

    # Pull Sensor Power Data
    grid = pw.grid()
    solar = pw.solar()
    battery = pw.battery()
    home = pw.home()

    # Display Data
    if not quiet_mode:
        print("Battery power level: %0.0f%%" % pw.level() + "     grid stat: "+pw.grid_status())
    #print("Combined power metrics: %r" % pw.power())
    
    # Display Power in kW
    if not quiet_mode:
        print("Grid Power: %0.2fkW" % (float(grid)/1000.0))
        print("Solar Power: %0.2fkW" % (float(solar)/1000.0))
        print("Battery Power: %0.2fkW" % (float(battery)/1000.0))
        print("Home Power: %0.2fkW" % (float(home)/1000.0))
        print("")
    
    #print("temps: "+str(pw.temps())) #not supported

    strstat = tes_version+"<br>"
    freq=0
    a = pw.battery(verbose=True)
    if a and 'frequency' in a:
        freq=a['frequency']
        if not quiet_mode:
            print("Frequency: %0.3fHz" % freq)
        if b_send_status:
            strstat += print_to_string("Frequency: %0.3fHz<br>" % freq)

    if b_send_status:
        strstat += print_to_string("Powerwall Uptime: %s<br>" % pw.uptime())
        strstat += print_to_string("Battery power level: %0.0f%%<br>" % pw.level() + "     grid stat: "+pw.grid_status())
        strstat += print_to_string("Grid Power: %0.2fkW<br>" % (float(grid)/1000.0))
        strstat += print_to_string("Solar Power: %0.2fkW<br>" % (float(solar)/1000.0))
        strstat += print_to_string("Home Power: %0.2fkW<br>" % (float(home)/1000.0))

        if notify_datetime != False:
            strstat += "Last notification: "+notify_datetime.strftime("%Y-%m-%d %H:%M:%S")+"<br>"
        if down_datetime != False:
            strstat += "Most recent seen grid switch to down: "+down_datetime.strftime("%Y-%m-%d %H:%M:%S")+"<br>"
        
        setStatus(strstat)
        
        
        

    #print("test battery discharge rate %0.2fkW freq: %0.3fHz" % (float(battery)/1000.0,float(freq) ))
    if (pw.grid_status() != prev_grid_stat and pw.grid_status() != 'SYNCING'):
        if pw.grid_status() == 'DOWN':
            down_datetime = datetime.now()
            bPrev_grid_up = False
        if (bPrev_grid_up == False):
            # send notice
            if (notify("GRID POWER  "+pw.grid_status() ) == False):
                prev_grid_stat = pw.grid_status() # only update prev_grid_stat if notification went through
                bPrev_grid_up = (pw.grid_status == "UP");

    if (pw.grid_status == 'UP'):
        if (abs(pw.level() - prev_battery_level) > 15) and (pw.level()>99 or pw.level()<15): # 15% power level change
            prev_battery_level = pw.level()
            notify_vibrate("battery: %0.0f%%" % (pw.level(),float(freq)));
    if (pw.grid_status == 'DOWN'):
        if abs(freq - prev_freq)>2: #change in frequency
            prev_freq = freq
            prev_battery_level = pw.level()
            notify_vibrate("battery percent charge: %0.0f%% freq: %0.3fHz" % (pw.level(),float(freq)));

        if abs(pw.level() - prev_battery_level) > 15: # 15% power level change
            prev_battery_level = pw.level()
            notify_vibrate("battery percent charge: %0.0f%% freq: %0.3fHz" % (pw.level(),float(freq)));

    if not quiet_mode:
        print("") 
        print("") 
        
def start_loop():
    while True:
        tesla_loop(True)  #every 15 seconds
        
        time.sleep(7)
        tunnel_loop()  #every 7 to 8 seconds
        time.sleep(8)
        tunnel_loop()
        
        tesla_loop()  #every 15 seconds
        
        time.sleep(7)
        tunnel_loop()  #every 7 to 8 seconds
        time.sleep(8)
        tunnel_loop()

        tesla_loop()  #every 15 seconds
        
        time.sleep(7)
        tunnel_loop()  #every 7 to 8 seconds
        time.sleep(8)
        tunnel_loop()

        tesla_loop()  #every 15 seconds
        
        time.sleep(7)
        tunnel_loop()  #every 7 to 8 seconds
        time.sleep(8)
        tunnel_loop()

 


#
#
#                                gateway stuff ends here
#
#

def setStatus(str):
    #this function mostly for posting errors
    try:
        conn = http.client.HTTPSConnection(php_website+":443", timeout=20)
        conn.request("POST", "/s/tes.php",
          urllib.parse.urlencode({
            "pwtes": php_password,
            "set_status": str,
          }), { "Content-type": "application/x-www-form-urlencoded", "Cookie" : "humans_21909=1" })
        response=conn.getresponse()
    finally:
        conn.close()

def getStatus():
    #for test purposes only - not used in loops
    try:
        conn = http.client.HTTPSConnection(php_website+":443", timeout=20)
        conn.request("POST", "/s/tes.php",
          urllib.parse.urlencode({
            "pwtes": php_password,
            "get_status": 1,
          }), { "Content-type": "application/x-www-form-urlencoded","Cookie" : "humans_21909=1" })
        response=conn.getresponse()
        resp_text = response.read().decode('utf-8')
    finally:
        conn.close()
    print(resp_text)


def setTestTunnel(val,ip=''):
    try:
        conn = http.client.HTTPSConnection(php_website+":443", timeout=20)
        if val == False:
            val = "0"
        conn.request("POST", "/s/tes.php",
          urllib.parse.urlencode({
            "pwtes": php_password,
            "start_tunnel": val,
            "tunnel_ip":ip,
          }), { "Content-type": "application/x-www-form-urlencoded", "Cookie" : "humans_21909=1" })
        response=conn.getresponse()
    finally:
        conn.close()

def getTestTunnel():
    try:
        conn = http.client.HTTPSConnection(php_website+":443", timeout=20)
        conn.request("POST", "/s/tes.php",
          urllib.parse.urlencode({
            "pwtes": php_password,
            "get_tunnel": "a",
          }), { "Content-type": "application/x-www-form-urlencoded", "Cookie" : "humans_21909=1" })
        response=conn.getresponse()
        resp_text = response.read().decode('utf-8')
        objs = json.loads(resp_text)
    except:
        conn.close()
        return False

    conn.close()
    if isinstance(objs,dict)==False:
        return False
    if "tunnel" in objs:
        return objs['tunnel']
    return False

def notify(msg):  #send notification to george's phone
    global notify_datetime
    try:
        conn = http.client.HTTPSConnection("api.pushover.net:443", timeout=20)
        conn.request("POST", "/1/messages.json",
          urllib.parse.urlencode({
            "token": cred.pushover_token,
            "user": cred.pushover_user,
            "message": msg,
          }), { "Content-type": "application/x-www-form-urlencoded" })
        response=conn.getresponse()
        if not quiet_mode:
            print("notify status: "+str(response.status));
    except (Exception):
        conn.close()
        return True
    conn.close()
    notify_datetime = datetime.now()
    return False

def notify_vibrate(msg):  #send notification to george's phone
    try:
        conn = http.client.HTTPSConnection("api.pushover.net:443", timeout=20)
        conn.request("POST", "/1/messages.json",
          urllib.parse.urlencode({
            "token": cred.pushover_token,
            "user": cred.pushover_user,
            "sound": "vibrate",
            "message": msg,
          }), { "Content-type": "application/x-www-form-urlencoded" })
        response=conn.getresponse()
    finally:
        conn.close()


def tunnel_loop():
    ip=getTestTunnel()
    if ip==False:
        return
    
    setTestTunnel(0) #clear this flag so we don't get in an infinite loop of creating tunnels
    
    if re.match('^[0-9\.]*$',ip) == False:
        print("error with ip: "+ip)
        return
    str='ssh -fN -R localhost:8023:localhost:22 -p '+cred.tunnel_port+' '+cred.username+'@'+ip;
    print(str)
    os.system(str)
    


#
#
#  v15 - local webserver additions (implementation lives in tes_web.py)
#
#

last_web_command = None


def get_pw():
    """Return the shared pypowerwall object (or False before first connect)."""
    global pw
    return pw


def handle_web_command(cmd):
    """Handle a command POSTed to /data.

    This is a stub for future use.  When commands are implemented, add them
    here, for example:
        if cmd.get("action") == "go_offgrid":
            go_offgrid(True)
    """
    global last_web_command
    last_web_command = cmd
    print("tes_web command received: %r" % cmd)
    return {"accepted": True}


if __name__ == "__main__":
    for i in range(1, len(sys.argv)):
        if sys.argv[i] == "-q":
            quiet_mode=True
            print("quiet mode")
        elif sys.argv[i] == "-t1":
            force_grid_down_test=True
            print("grid-down web test mode")

    # -----------------------------------------------------------------
    # v15: start the local webserver.  A bind failure (for example port
    # 80 without root) is non-fatal; the existing loop still runs.
    # -----------------------------------------------------------------
    try:
        import tes_web
        tes_web.start_web_server(
            get_pw,
            command_callback=handle_web_command,
            grid_status_override=("DOWN" if force_grid_down_test else None)
        )
    except Exception as e:
        print("tes_web: webserver failed to start: %s" % e)

    start_loop()

print("module loaded")

