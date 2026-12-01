tes_version="tes v16"
quiet_mode=False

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
powerwall_timeout=20  # pypowerwall HTTPS timeout; default is 5s, which can be too short for slow gateway responses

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
force_grid_down_test=False   # -t1: web /data reports grid DOWN for display testing
force_disconnect_test=False  # -t2: web /data reports pw.is_connected() == False for display testing
notify_datetime=False
down_datetime=False

pypowerwall.set_debug(False)


def debug_print(*args, **kwargs):
    """Print to the console only when quiet_mode is False."""
    if not quiet_mode:
        print(*args, **kwargs)

    
def print_to_string(*args, **kwargs):
    output = io.StringIO()
    sep = kwargs.get('sep', ' ')
    end = kwargs.get('end', '\n')
    output.write(sep.join(str(a) for a in args) + end)
    contents = output.getvalue()
    output.close()
    return contents

def pw_is_connected():
    """Return True if the shared pypowerwall object reports connected.

    This only emits debug output for the failure modes we are trying to
    distinguish; a normal successful check stays quiet.
    """
    global pw
    if not pw:
        return False
    try:
        return pw.is_connected()
    except Exception as exc:
        debug_print("pw_is_connected: pw.is_connected() raised %s: %s" %
                    (type(exc).__name__, exc))
        return False


def tesla_connect():
    global pw
    debug_print("tesla_connect: creating a new pypowerwall session for host %s" % host)
    try:
        pw = pypowerwall.Powerwall(host,password,email,timezone,cache_expire,timeout=powerwall_timeout)
    except Exception as exc:
        pw = False
        debug_print("tesla_connect: EXCEPTION creating Powerwall object: %s: %s" %
                    (type(exc).__name__, exc))
        return

    if not pw:
        debug_print("tesla_connect: pypowerwall.Powerwall() returned a false/None object")
        return

    debug_print("tesla_connect: Powerwall object created (mode=%s, cloudmode=%s); checking pw.is_connected()" %
                (getattr(pw, 'mode', '?'), getattr(pw, 'cloudmode', '?')))
    if pw_is_connected():
        debug_print("tesla_connect: SUCCESS - new session is connected to the powerwall")
    else:
        debug_print("tesla_connect: FAILURE - object was created but pw.is_connected() returned False (no working session)")


#pass True or False    
def go_offgrid(b):
    global pw
    global pw_connected
    
    if not pw or not pw_is_connected():
        debug_print("go_offgrid: powerwall not connected; calling tesla_connect()")
        tesla_connect()
    
    if not pw:
        debug_print("go_offgrid: can't connect to powerwall (no pypowerwall object)")
        return

    if not pw_is_connected():
        debug_print("go_offgrid: can't connect to powerwall (pw.is_connected() returned False)")
        return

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
    global bPrev_grid_up

    # ---- connection / session debugging ----
    if not pw:
        debug_print("tesla_loop: pw is %r; no pypowerwall object exists - calling tesla_connect()" % pw)
        tesla_connect()
    elif not pw_is_connected():
        debug_print("tesla_loop: existing pypowerwall object is not connected - calling tesla_connect() to try a new session")
        tesla_connect()

    if not pw:
        debug_print("tesla_loop: tesla_connect() did not create a pypowerwall object")
        if pw_connected:
            pw_connected=False
            debug_print("can't connect to powerwall - waiting 20 seconds (no pypowerwall object)")
        time.sleep(20) #wait  - powerwall may be rebooting or network down
        return

    if not pw_is_connected():
        if pw_connected:
            pw_connected=False
            debug_print("can't connect to powerwall - waiting 20 seconds (pw.is_connected() returned False)")
        time.sleep(20) #wait  - powerwall may be rebooting or network down
        return

    pw_connected=True

    # ---- pull sensor data with explicit failure reporting ----
    try:
        uptime = pw.uptime()
        grid = pw.grid()
        solar = pw.solar()
        battery = pw.battery()
        home = pw.home()
        battery_level = pw.level()
        grid_status = pw.grid_status()
        battery_verbose = pw.battery(verbose=True)
    except Exception as exc:
        debug_print("tesla_loop: EXCEPTION while reading powerwall data: %s: %s" %
                    (type(exc).__name__, exc))
        if pw_connected:
            pw_connected=False
        debug_print("can't connect to powerwall - waiting 20 seconds (exception while reading data)")
        time.sleep(20)
        return

    # pypowerwall normally returns None instead of raising on a timed-out or
    # refused request, so check each value explicitly.
    missing = []
    for name, value in (("grid", grid), ("solar", solar),
                        ("battery", battery), ("home", home)):
        if value is None:
            missing.append(name)
    if missing:
        debug_print("tesla_loop: pw.is_connected() was True, but the powerwall returned no data for: %s "
                    "(grid=%r solar=%r battery=%r home=%r) - skipping this cycle "
                    "(no new session requested yet; connection will be re-checked next loop)" %
                    (", ".join(missing), grid, solar, battery, home))
        time.sleep(20)
        return

    if battery_level is None:
        debug_print("tesla_loop: pw.level() returned None - skipping this cycle")
        time.sleep(20)
        return

    if grid_status is None:
        debug_print("tesla_loop: pw.grid_status() returned None - skipping this cycle")
        time.sleep(20)
        return

    # Some System Info
    #print("Site Name: %s - Firmware: %s - DIN: %s" % (pw.site_name(), pw.version(), pw.din()))
    debug_print("System Uptime: %s\n" % uptime)

    # Display Data
    debug_print("Battery power level: %0.0f%%" % battery_level + "     grid stat: "+grid_status)
    #print("Combined power metrics: %r" % pw.power())
    
    # Display Power in kW
    debug_print("Grid Power: %0.2fkW" % (float(grid)/1000.0))
    debug_print("Solar Power: %0.2fkW" % (float(solar)/1000.0))
    debug_print("Battery Power: %0.2fkW" % (float(battery)/1000.0))
    debug_print("Home Power: %0.2fkW" % (float(home)/1000.0))
    debug_print("")
    
    #print("temps: "+str(pw.temps())) #not supported

    freq=0
    freq_available = False
    if isinstance(battery_verbose, dict) and 'frequency' in battery_verbose:
        try:
            freq = float(battery_verbose['frequency'])
            freq_available = True
        except (TypeError, ValueError):
            debug_print("tesla_loop: could not convert battery frequency %r to float" %
                        battery_verbose['frequency'])
    else:
        debug_print("tesla_loop: battery(verbose=True) did not return a usable 'frequency' field (returned %r)" %
                    battery_verbose)

    if freq_available:
        debug_print("Frequency: %0.3fHz" % freq)

    if b_send_status:
        strstat = tes_version+"<br>"
        if freq_available:
            strstat += print_to_string("Frequency: %0.3fHz<br>" % freq)
        strstat += print_to_string("Powerwall Uptime: %s<br>" % uptime)
        strstat += print_to_string("Battery power level: %0.0f%%<br>" % battery_level + "     grid stat: "+grid_status)
        strstat += print_to_string("Grid Power: %0.2fkW<br>" % (float(grid)/1000.0))
        strstat += print_to_string("Solar Power: %0.2fkW<br>" % (float(solar)/1000.0))
        strstat += print_to_string("Home Power: %0.2fkW<br>" % (float(home)/1000.0))

        if notify_datetime != False:
            strstat += "Last notification: "+notify_datetime.strftime("%Y-%m-%d %H:%M:%S")+"<br>"
        if down_datetime != False:
            strstat += "Most recent seen grid switch to down: "+down_datetime.strftime("%Y-%m-%d %H:%M:%S")+"<br>"
        
        setStatus(strstat)
        
        
        

    #print("test battery discharge rate %0.2fkW freq: %0.3fHz" % (float(battery)/1000.0,float(freq) ))
    if (grid_status != prev_grid_stat and grid_status != 'SYNCING'):
        if grid_status == 'DOWN':
            down_datetime = datetime.now()
            bPrev_grid_up = False
        if (bPrev_grid_up == False):
            # send notice
            if (notify("GRID POWER  "+grid_status ) == False):
                prev_grid_stat = grid_status # only update prev_grid_stat if notification went through
                bPrev_grid_up = (grid_status == "UP")

    if (grid_status == 'UP'):
        if (abs(battery_level - prev_battery_level) > 15) and (battery_level>99 or battery_level<15): # 15% power level change
            prev_battery_level = battery_level
            notify_vibrate("battery: %0.0f%%" % battery_level)
    if (grid_status == 'DOWN'):
        if abs(freq - prev_freq)>2: #change in frequency
            prev_freq = freq
            prev_battery_level = battery_level
            notify_vibrate("battery percent charge: %0.0f%% freq: %0.3fHz" % (battery_level,float(freq)))

        if abs(battery_level - prev_battery_level) > 15: # 15% power level change
            prev_battery_level = battery_level
            notify_vibrate("battery percent charge: %0.0f%% freq: %0.3fHz" % (battery_level,float(freq)))

    debug_print("") 
    debug_print("") 
        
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
    debug_print(resp_text)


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
        debug_print("notify status: "+str(response.status));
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
        debug_print("error with ip: "+ip)
        return
    str='ssh -fN -R localhost:8023:localhost:22 -p '+cred.tunnel_port+' '+cred.username+'@'+ip;
    debug_print(str)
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
    debug_print("tes_web command received: %r" % cmd)
    return {"accepted": True}


if __name__ == "__main__":
    for i in range(1, len(sys.argv)):
        if sys.argv[i] == "-q":
            quiet_mode=True
            print("quiet mode") # one of the very few things to print out in quiet mode
        elif sys.argv[i] == "-deb":
            pypowerwall.set_debug(True)
            print("pypowerwall debug enabled") # one of the very few things to print out in quiet mode
        elif sys.argv[i] == "-t1":
            force_grid_down_test=True
            debug_print("grid-down web test mode")
        elif sys.argv[i] == "-t2":
            force_disconnect_test=True
            debug_print("powerwall not-connected web test mode")

    print(tes_version) # one of the very few things to print out in quiet mode

    # -----------------------------------------------------------------
    # v15: start the local webserver.  A bind failure (for example port
    # 80 without root) is non-fatal; the existing loop still runs.
    # -----------------------------------------------------------------
    try:
        import tes_web
        tes_web.start_web_server(
            get_pw,
            command_callback=handle_web_command,
            grid_status_override=("DOWN" if force_grid_down_test else None),
            force_not_connected=force_disconnect_test,
            quiet=quiet_mode,
            version=tes_version
        )
    except Exception as e:
        debug_print("tes_web: webserver failed to start: %s" % e)

    start_loop()

debug_print("module loaded")

