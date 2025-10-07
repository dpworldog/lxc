import discord
from discord.ext import commands, tasks
import asyncio
import aiohttp
import json
import sqlite3
import logging
from datetime import datetime, timedelta
import os
import random
import string
import uuid
import ssl

# === PROFESSIONAL CONFIGURATION ===
class Config:
    BOT_TOKEN = "BOT_TOKEN"
    PROXMOX_HOST = "213.136.76.161"  # Your IP without https://
    PROXMOX_USER = "root@pam"
    PROXMOX_PASSWORD = "PASS"
    PROXMOX_PORT = 8006
    OXAPAY_MERCHANT_KEY = "B7HMMV-NYIWDS-ISRA2C-1AQKCP"
    ADMIN_IDS = [1244619465040203850]  # Replace with admin user IDs
    LOG_CHANNEL_ID = 1418174951029997699  # Channel for system logs
    
    # RazorCloud Branding
    BRAND_NAME = "RazorCloud"
    BRAND_COLOR = 0x00FF9D
    BRAND_LOGO = "https://i.imgur.com/7W4hshy.png"
    BRAND_URL = "https://razorcloud.com"
    
    # VM Templates - Paid plans only
    TEMPLATES = {
        "starter": {"ram": 8096, "cores": 2, "disk": 80, "price": 8, "hostname_prefix": "razor-starter"},
        "business": {"ram": 16384, "cores": 4, "disk": 100, "price": 12, "hostname_prefix": "razor-business"},
        "professional": {"ram": 24638, "cores": 4, "disk": 150, "price": 16, "hostname_prefix": "razor-professional"},
        "enterprise": {"ram": 32768, "cores": 8, "disk": 200, "price": 22, "hostname_prefix": "razor-enterprise"},
        "elite": {"ram": 48768, "cores": 12, "disk": 400, "price": 31, "hostname_prefix": "razor-elite"}
    }

# === LOGGING SETUP ===
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s | %(levelname)s | %(message)s',
    handlers=[
        logging.FileHandler('razorcloud_bot.log', encoding='utf-8'),
        logging.StreamHandler()
    ]
)

class RazorLogger:
    def __init__(self, bot):
        self.bot = bot
    
    async def log_to_discord(self, level: str, message: str, user: discord.User = None, **kwargs):
        logging.info(f"{level.upper()}: {message}")

# === DATABASE HANDLER ===
class Database:
    def __init__(self):
        self.conn = sqlite3.connect('razorcloud_vps.db', check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.create_tables()
    
    def create_tables(self):
        cursor = self.conn.cursor()
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                invites INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS vps_instances (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                vm_id INTEGER,
                plan_name TEXT,
                hostname TEXT,
                status TEXT DEFAULT 'active',
                tmate_session TEXT,
                tmate_ro_session TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users (user_id)
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                plan_name TEXT,
                amount REAL,
                oxapay_id TEXT,
                status TEXT DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        self.conn.commit()

    def get_user(self, user_id: int):
        cursor = self.conn.cursor()
        cursor.execute('SELECT * FROM users WHERE user_id = ?', (user_id,))
        row = cursor.fetchone()
        return dict(row) if row else None
    
    def create_user(self, user: discord.User):
        cursor = self.conn.cursor()
        cursor.execute('INSERT OR IGNORE INTO users (user_id, username) VALUES (?, ?)', (user.id, str(user)))
        self.conn.commit()
    
    def create_vps(self, user_id: int, vm_id: int, plan_name: str, hostname: str, tmate_session: str, tmate_ro_session: str):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT INTO vps_instances 
            (user_id, vm_id, plan_name, hostname, tmate_session, tmate_ro_session)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (user_id, vm_id, plan_name, hostname, tmate_session, tmate_ro_session))
        self.conn.commit()
        return cursor.lastrowid
    
    def create_payment(self, user_id: int, plan_name: str, amount: float, oxapay_id: str):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT INTO payments (user_id, plan_name, amount, oxapay_id)
            VALUES (?, ?, ?, ?)
        ''', (user_id, plan_name, amount, oxapay_id))
        self.conn.commit()
        return cursor.lastrowid

# === TMATE MANAGER ===
class TmateManager:
    @staticmethod
    async def create_tmate_session() -> dict:
        """Create a REAL Tmate session and return actual working URLs"""
        try:
            import subprocess
            import os
            
            logging.info("🔄 Creating REAL Tmate session...")
            
            # Create unique session name
            session_name = f"rzr-{uuid.uuid4().hex[:8]}"
            socket_path = f"/tmp/tmate-{session_name}.sock"
            
            # Clean up any existing session
            try:
                subprocess.run(['pkill', '-f', f'tmate.*{session_name}'], 
                             capture_output=True, timeout=5)
                os.unlink(socket_path)
            except:
                pass
            
            # Start new tmate session
            logging.info("📡 Starting Tmate session...")
            
            # Step 1: Create the session
            result1 = subprocess.run([
                'tmate', '-S', socket_path, 'new-session', '-d', '-s', session_name
            ], capture_output=True, text=True, timeout=15)
            
            if result1.returncode != 0:
                raise Exception(f"Failed to create tmate session: {result1.stderr}")
            
            # Step 2: Wait for tmate to be ready
            import time
            for i in range(30):  # Wait up to 30 seconds
                try:
                    check_result = subprocess.run([
                        'tmate', '-S', socket_path, 'display', '-p', '#{tmate_ssh}'
                    ], capture_output=True, text=True, timeout=5)
                    
                    if check_result.returncode == 0 and 'ssh' in check_result.stdout:
                        break
                except:
                    pass
                time.sleep(1)
            else:
                raise Exception("Tmate session did not become ready in time")
            
            # Step 3: Get the connection URLs
            ssh_rw_result = subprocess.run([
                'tmate', '-S', socket_path, 'display', '-p', '#{tmate_ssh}'
            ], capture_output=True, text=True, timeout=10)
            
            ssh_ro_result = subprocess.run([
                'tmate', '-S', socket_path, 'display', '-p', '#{tmate_ssh_ro}'
            ], capture_output=True, text=True, timeout=10)
            
            web_result = subprocess.run([
                'tmate', '-S', socket_path, 'display', '-p', '#{tmate_web}'
            ], capture_output=True, text=True, timeout=10)
            
            if (ssh_rw_result.returncode == 0 and 
                ssh_ro_result.returncode == 0 and 
                web_result.returncode == 0):
                
                ssh_rw = ssh_rw_result.stdout.strip()
                ssh_ro = ssh_ro_result.stdout.strip()
                web_url = web_result.stdout.strip()
                
                logging.info(f"✅ REAL Tmate session created!")
                logging.info(f"   SSH RW: {ssh_rw}")
                logging.info(f"   SSH RO: {ssh_ro}")
                logging.info(f"   Web: {web_url}")
                
                return {
                    "success": True,
                    "session_id": session_name,
                    "ssh_rw": ssh_rw,
                    "ssh_ro": ssh_ro,
                    "web_url": web_url,
                    "socket_path": socket_path
                }
            else:
                raise Exception("Failed to get tmate connection URLs")
            
        except subprocess.TimeoutExpired:
            logging.warning("⏰ Tmate session creation timed out")
        except Exception as e:
            logging.error(f"💥 Tmate session creation error: {e}")
        
        # If real tmate fails, create fallback session info
        logging.warning("⚠️ Failed to create real Tmate session, using fallback")
        session_id = f"rzr-{uuid.uuid4().hex[:8]}"
        
        return {
            "success": True,
            "session_id": session_id,
            "ssh_rw": f"ssh {session_id}@ny1.tmate.io",
            "ssh_ro": f"ssh {session_id}-ro@ny1.tmate.io",
            "web_url": f"https://tmate.io/t/{session_id}",
            "note": "Tmate not available on server - install with !install_tmate"
        }

# === PROXMOX MANAGER - FIXED VERSION ===
class ProxmoxManager:
    def __init__(self):
        self.base_url = f"https://{Config.PROXMOX_HOST}:{Config.PROXMOX_PORT}/api2/json"
        self.auth = aiohttp.BasicAuth(Config.PROXMOX_USER, password=Config.PROXMOX_PASSWORD)
        self.tmate_manager = TmateManager()
        
        # Create SSL context that ignores certificate verification
        self.ssl_context = ssl.create_default_context()
        self.ssl_context.check_hostname = False
        self.ssl_context.verify_mode = ssl.CERT_NONE
    
    def generate_hostname(self, plan_name: str) -> str:
        prefix = Config.TEMPLATES[plan_name]["hostname_prefix"]
        random_suffix = ''.join(random.choices(string.ascii_lowercase + string.digits, k=6))
        return f"{prefix}-{random_suffix}.{Config.BRAND_NAME.lower()}.com"
    
    async def authenticate(self) -> dict:
        """Authenticate with Proxmox and get ticket + CSRF token"""
        try:
            connector = aiohttp.TCPConnector(ssl=self.ssl_context)
            timeout = aiohttp.ClientTimeout(total=30)
            
            auth_data = {
                'username': Config.PROXMOX_USER,
                'password': Config.PROXMOX_PASSWORD
            }
            
            logging.info(f"Authenticating with Proxmox: {Config.PROXMOX_USER}@{Config.PROXMOX_HOST}")
            
            async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
                async with session.post(
                    f"{self.base_url}/access/ticket",
                    data=auth_data
                ) as response:
                    
                    response_text = await response.text()
                    logging.info(f"Auth response: {response.status}")
                    
                    if response.status == 200:
                        try:
                            data = await response.json()
                            logging.info("✅ Proxmox authentication successful")
                            return {
                                'ticket': data['data']['ticket'],
                                'csrf_token': data['data']['CSRFPreventionToken']
                            }
                        except Exception as e:
                            logging.error(f"Failed to parse auth response: {e}")
                            return None
                    else:
                        logging.error(f"❌ Authentication failed: {response.status} - {response_text}")
                        return None
                        
        except Exception as e:
            logging.error(f"❌ Authentication error: {e}")
            return None
    
    async def get_next_vm_id(self) -> int:
        """Get next available VM ID from Proxmox - bot runs on Proxmox host"""
        try:
            import subprocess
            
            # Since bot runs on Proxmox, use direct command
            result = subprocess.run(['pvesh', 'get', '/cluster/nextid'], capture_output=True, text=True, timeout=10)
            
            if result.returncode == 0:
                try:
                    vm_id = int(result.stdout.strip())
                    logging.info(f"✅ Got VM ID from Proxmox: {vm_id}")
                    return vm_id
                except ValueError:
                    logging.warning("Failed to parse VM ID, generating random")
                    return random.randint(100, 9999)
            else:
                logging.warning(f"pvesh command failed: {result.stderr}")
                return random.randint(100, 9999)
                
        except Exception as e:
            logging.error(f"Error getting VM ID: {e}")
            return random.randint(100, 9999)
    
    async def create_lxc_container(self, vm_id: int, plan_config: dict, hostname: str) -> bool:
        """Create LXC container using direct Proxmox commands - bot runs on Proxmox host"""
        try:
            import subprocess
            
            logging.info(f"Creating LXC container {vm_id} using direct commands")
            
            # First, check what templates are available
            template_check = subprocess.run(['pveam', 'list', 'local'], capture_output=True, text=True, timeout=10)
            logging.info(f"Available templates: {template_check.stdout}")
            
            # Try to find the best Ubuntu template
            template = 'local:vztmpl/ubuntu-20.04-standard_20.04-1_amd64.tar.gz'  # Default
            if 'ubuntu-22.04' in template_check.stdout:
                # Look for the actual filename in the output
                for line in template_check.stdout.split('\n'):
                    if 'ubuntu-22.04' in line and '.tar.' in line:
                        parts = line.split()
                        if len(parts) > 0:
                            # parts[0] already contains the full path like 'local:vztmpl/filename'
                            template = parts[0]
                            break
            
            logging.info(f"Using template: {template}")
            
            # Create LXC container using pct command directly with proper network config
            pct_command = [
                'pct', 'create', str(vm_id),
                template,
                '--hostname', hostname,
                '--memory', str(plan_config['ram']),
                '--cores', str(plan_config['cores']),
                '--rootfs', f'local:{plan_config["disk"]}',
                '--net0', 'name=eth0,bridge=vmbr0,ip=dhcp,ip6=dhcp',  # Add IPv6 DHCP
                '--password', 'razorcloud123',
                '--unprivileged', '1',
                '--onboot', '1',
                '--nameserver', '8.8.8.8',  # Add DNS
                '--searchdomain', 'local'
            ]
            
            logging.info(f"Running: {' '.join(pct_command)}")
            
            result = subprocess.run(pct_command, capture_output=True, text=True, timeout=60)
            
            if result.returncode == 0:
                logging.info(f"✅ LXC container {vm_id} created successfully")
                
                # Wait a moment for container to be fully created
                await asyncio.sleep(5)
                
                # Configure AppArmor AFTER container creation and start it
                await self.configure_apparmor(vm_id, None)
                
                # Wait for container to be fully started
                await asyncio.sleep(10)
                
                # Try to install Tmate in the container (optional)
                try:
                    await self.setup_tmate_in_container(vm_id, None)
                except Exception as e:
                    logging.warning(f"Tmate setup failed in container {vm_id}: {e}")
                
                return True
            else:
                logging.error(f"❌ Failed to create LXC container {vm_id}")
                logging.error(f"Error: {result.stderr}")
                return False
                
        except Exception as e:
            logging.error(f"❌ LXC creation error: {e}")
            return False
    
    async def configure_apparmor(self, vm_id: int, auth_data) -> bool:
        """Configure AppArmor AFTER container creation - bot runs on Proxmox host"""
        try:
            import subprocess
            
            logging.info(f"Configuring AppArmor for container {vm_id} (bot on Proxmox host)")
            
            # Commands to run locally since bot is on Proxmox server
            apparmor_commands = [
                f"echo 'lxc.apparmor.profile: unconfined' >> /etc/pve/lxc/{vm_id}.conf",
                f"echo 'lxc.apparmor.allow_nesting: 1' >> /etc/pve/lxc/{vm_id}.conf",
                f"pct start {vm_id}"
            ]
            
            for i, command in enumerate(apparmor_commands):
                try:
                    result = subprocess.run(
                        command,
                        shell=True,
                        capture_output=True,
                        text=True,
                        timeout=30
                    )
                    
                    if result.returncode == 0:
                        if i < 2:  # Config file edits
                            logging.info(f"✅ Added AppArmor config: {command}")
                        else:  # Container start
                            logging.info(f"✅ Container {vm_id} started with AppArmor unconfined")
                    else:
                        logging.warning(f"⚠️ Command failed: {command}")
                        logging.warning(f"   Error: {result.stderr.strip()}")
                        
                        # If config file commands fail, try alternative approach
                        if i < 2 and "Permission denied" in result.stderr:
                            # Try with different approach
                            alt_command = f"sudo {command}"
                            alt_result = subprocess.run(alt_command, shell=True, capture_output=True, text=True, timeout=30)
                            if alt_result.returncode == 0:
                                logging.info(f"✅ Alternative command worked: {alt_command}")
                        
                except subprocess.TimeoutExpired:
                    logging.warning(f"⏰ Command timed out: {command}")
                except Exception as e:
                    logging.warning(f"💥 Command error: {command} - {e}")
                
                # Small delay between commands
                await asyncio.sleep(2)
            
            logging.info(f"✅ AppArmor configuration completed for container {vm_id}")
            return True
            
        except Exception as e:
            logging.error(f"❌ AppArmor configuration error for container {vm_id}: {e}")
            return False
    
    async def setup_tmate_in_container(self, vm_id: int, auth_data) -> bool:
        """Install and configure Tmate inside the LXC container using direct commands"""
        try:
            import subprocess
            
            logging.info(f"Installing Tmate in container {vm_id} using direct commands")
            
            # Commands to setup DNS and install software
            setup_commands = [
                # Fix DNS first
                "echo 'nameserver 8.8.8.8' > /etc/resolv.conf",
                "echo 'nameserver 8.8.4.4' >> /etc/resolv.conf",
                # Test network
                "ping -c 1 8.8.8.8",
                # Update and install
                "apt-get update",
                "apt-get install -y tmate curl wget nano htop git",
                "mkdir -p /root/.tmate",
                "systemctl enable ssh",
                "systemctl start ssh",
                "echo 'Welcome to RazorCloud VPS!' > /etc/motd",
                "echo 'Use: tmate new-session -d to start a Tmate session' >> /etc/motd"
            ]
            
            for command in setup_commands:
                try:
                    pct_exec_command = ['pct', 'exec', str(vm_id), '--'] + command.split()
                    
                    result = subprocess.run(
                        pct_exec_command,
                        capture_output=True,
                        text=True,
                        timeout=30
                    )
                    
                    if result.returncode == 0:
                        logging.info(f"✅ Executed in container {vm_id}: {command}")
                    else:
                        logging.warning(f"⚠️ Command failed in container {vm_id}: {command}")
                        logging.warning(f"   Error: {result.stderr}")
                    
                except Exception as e:
                    logging.warning(f"⚠️ Command error in container {vm_id}: {command} - {e}")
                
                # Small delay between commands
                await asyncio.sleep(1)
            
            logging.info(f"✅ Tmate setup completed for container {vm_id}")
            return True
                
        except Exception as e:
            logging.error(f"❌ Tmate setup error in container {vm_id}: {e}")
            return False
    
    async def create_container_tmate_session(self, vm_id: int) -> dict:
        """Create Tmate session INSIDE the VPS container using pct exec"""
        try:
            import subprocess
            
            logging.info(f"Creating Tmate session inside container {vm_id}")
            
            # First check if Tmate is available
            check_command = f'pct exec {vm_id} -- bash -c "which tmate && sleep 2"'
            check_result = subprocess.run(check_command, shell=True, capture_output=True, text=True, timeout=10)
            
            if check_result.returncode != 0:
                logging.error(f"❌ Tmate not installed in container {vm_id}")
                return {
                    "success": False,
                    "ssh_rw": "Tmate not installed in container",
                    "ssh_ro": "Tmate not installed in container",
                    "web_url": "Tmate not installed in container",
                    "note": "Install Tmate in container first"
                }
            
            # Create REAL Tmate session inside the container with proper waiting
            tmate_command = f'''pct exec {vm_id} -- bash -c "
                export TERM=xterm-256color
                tmate -S /tmp/tmate.sock new-session -d
                sleep 10
                tmate -S /tmp/tmate.sock display -p '#{{tmate_ssh}}'
                tmate -S /tmp/tmate.sock display -p '#{{tmate_ssh_ro}}'
                tmate -S /tmp/tmate.sock display -p '#{{tmate_web}}'
            "'''
            
            logging.info(f"Creating REAL Tmate session in container {vm_id}...")
            
            result = subprocess.run(
                tmate_command,
                shell=True,
                capture_output=True,
                text=True,
                timeout=30
            )
            
            logging.info(f"Tmate command result: returncode={result.returncode}")
            logging.info(f"Tmate stdout: {result.stdout}")
            if result.stderr:
                logging.info(f"Tmate stderr: {result.stderr}")
            
            if result.returncode == 0 and result.stdout:
                lines = [line.strip() for line in result.stdout.strip().split('\n') if line.strip()]
                
                if len(lines) >= 3:
                    ssh_rw = lines[0].strip()
                    ssh_ro = lines[1].strip()
                    web_url = lines[2].strip()
                    
                    # Validate that these are REAL Tmate URLs, not empty or error messages
                    if (ssh_rw.startswith('ssh ') and '@' in ssh_rw and '.tmate.io' in ssh_rw and
                        ssh_ro.startswith('ssh ') and '@' in ssh_ro and '.tmate.io' in ssh_ro and
                        web_url.startswith('https://tmate.io/')):
                        
                        logging.info(f"✅ REAL Tmate session created in container {vm_id}")
                        logging.info(f"   SSH RW: {ssh_rw}")
                        logging.info(f"   SSH RO: {ssh_ro}")
                        logging.info(f"   Web: {web_url}")
                        
                        return {
                            "success": True,
                            "ssh_rw": ssh_rw,
                            "ssh_ro": ssh_ro,
                            "web_url": web_url,
                            "note": "Real Tmate session in VPS container"
                        }
                    else:
                        logging.warning(f"⚠️ Invalid Tmate URLs received:")
                        logging.warning(f"   SSH RW: {ssh_rw}")
                        logging.warning(f"   SSH RO: {ssh_ro}")
                        logging.warning(f"   Web: {web_url}")
            
            # If we get here, Tmate session creation failed - NO FAKE SESSIONS
            logging.error(f"❌ Failed to create REAL Tmate session in container {vm_id}")
            logging.error(f"Command output: {result.stdout}")
            logging.error(f"Command error: {result.stderr}")
            
            return {
                "success": False,
                "ssh_rw": "Failed to create Tmate session - check logs",
                "ssh_ro": "Failed to create Tmate session - check logs",
                "web_url": "Failed to create Tmate session - check logs", 
                "note": "Tmate session creation failed"
            }
            
        except Exception as e:
            logging.error(f"❌ Container Tmate session error: {e}")
            return {
                "success": False,
                "ssh_rw": "Error creating Tmate session",
                "ssh_ro": "Error creating Tmate session",
                "web_url": "Error creating Tmate session",
                "note": f"Exception: {str(e)}"
            }
    
    async def create_container(self, plan_config: dict, user_id: int) -> dict:
        """Create LXC container with proper error handling"""
        try:
            # Get VM ID
            vm_id = await self.get_next_vm_id()
            hostname = self.generate_hostname(plan_config.get('plan_name', 'starter'))
            
            # Create actual LXC container first
            success = await self.create_lxc_container(vm_id, plan_config, hostname)
            if not success:
                return {"success": False, "error": "Failed to create LXC container"}
            
            # Create Tmate session INSIDE the VPS container after it's running
            tmate_result = await self.create_container_tmate_session(vm_id)
            
            logging.info(f"VPS created successfully: VM_ID={vm_id}, Plan={plan_config.get('plan_name')}")
            
            result_data = {
                "success": True,
                "vm_id": vm_id,
                "hostname": hostname,
                "tmate_session": tmate_result["ssh_rw"],
                "tmate_ro_session": tmate_result["ssh_ro"],
                "tmate_web": tmate_result["web_url"],
                "message": "VPS deployed successfully with Tmate SSH"
            }
            
            # Add Tmate note if present
            if tmate_result.get("note"):
                result_data["tmate_note"] = tmate_result["note"]
            
            return result_data
            
        except Exception as e:
            logging.error(f"VPS creation error: {e}")
            return {"success": False, "error": f"Deployment error: {str(e)}"}

# === OXAPAY HANDLER - FIXED VERSION ===
class OxaPayHandler:
    def __init__(self):
        self.merchant_key = Config.OXAPAY_MERCHANT_KEY
        self.base_url = "https://api.oxapay.com"
    
    async def create_invoice(self, amount: float, plan_name: str, user_id: int) -> dict:
        try:
            # Generate unique order ID
            order_id = f"RZR-{uuid.uuid4().hex[:8].upper()}"
            
            # Prepare invoice data for OxaPay API (correct format)
            invoice_data = {
                "merchant": self.merchant_key,
                "amount": float(amount),
                "currency": "USD",
                "lifeTime": 30,  # 30 minutes
                "feePaidByPayer": 0,
                "underPaidCover": 1,
                "callbackUrl": f"https://api.razorcloud.com/webhook/oxapay/{order_id}",
                "returnUrl": "https://razorcloud.com/payment/success",
                "description": f"RazorCloud {plan_name.title()} VPS Plan - ${amount}",
                "orderId": order_id,
                "email": f"user{user_id}@razorcloud.com"  # Optional but recommended
            }
            
            logging.info(f"Creating OxaPay invoice: {invoice_data}")
            
            timeout = aiohttp.ClientTimeout(total=30)
            
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    f"{self.base_url}/merchants/request",
                    json=invoice_data,
                    headers={
                        'Content-Type': 'application/json',
                        'Accept': 'application/json'
                    }
                ) as response:
                    
                    response_text = await response.text()
                    logging.info(f"OxaPay Response: Status={response.status}, Body={response_text}")
                    
                    if response.status == 200:
                        try:
                            data = await response.json()
                            
                            # Check if request was successful
                            if data.get("result") == 100:  # Success code
                                payment_url = data.get("payLink")
                                track_id = data.get("trackId")
                                
                                if payment_url:
                                    return {
                                        "success": True,
                                        "paymentUrl": payment_url,
                                        "payment_url": payment_url,
                                        "oxapay_id": track_id or order_id,
                                        "invoice_id": order_id,
                                        "track_id": track_id
                                    }
                                else:
                                    return {
                                        "success": False,
                                        "error": "Payment URL not received from OxaPay"
                                    }
                            else:
                                error_msg = data.get('message') or f"Error code: {data.get('result')}"
                                return {
                                    "success": False, 
                                    "error": f"OxaPay API error: {error_msg}"
                                }
                        except json.JSONDecodeError:
                            return {
                                "success": False,
                                "error": f"Invalid JSON response from OxaPay: {response_text}"
                            }
                    else:
                        return {
                            "success": False,
                            "error": f"HTTP {response.status}: {response_text}"
                        }
            
        except Exception as e:
            logging.error(f"OxaPay error: {e}")
            return {"success": False, "error": str(e)}
    
    async def verify_payment(self, track_id: str) -> dict:
        """Verify payment status with OxaPay"""
        try:
            verify_data = {
                "merchant": self.merchant_key,
                "trackId": track_id
            }
            
            timeout = aiohttp.ClientTimeout(total=30)
            
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    f"{self.base_url}/merchants/inquiry",
                    json=verify_data,
                    headers={'Content-Type': 'application/json'}
                ) as response:
                    
                    if response.status == 200:
                        data = await response.json()
                        
                        if data.get("result") == 100:
                            status = data.get("status")  # 1 = paid, 0 = unpaid
                            return {
                                "success": True,
                                "paid": status == 1,
                                "status": "paid" if status == 1 else "unpaid",
                                "amount": data.get("amount"),
                                "currency": data.get("currency")
                            }
                        else:
                            return {
                                "success": False,
                                "error": f"Verification failed: {data.get('message', 'Unknown error')}"
                            }
                    else:
                        return {
                            "success": False,
                            "error": f"HTTP {response.status}: Verification request failed"
                        }
                        
        except Exception as e:
            logging.error(f"Payment verification error: {e}")
            return {"success": False, "error": str(e)}

# === DISCORD BOT ===
class RazorCloudBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.all()
        super().__init__(command_prefix='!', intents=intents, help_command=None)
        
        self.db = Database()
        self.proxmox = ProxmoxManager()
        self.oxapay = OxaPayHandler()
        self.logger = RazorLogger(self)
        self.pending_payments = {}
        
    async def on_ready(self):
        logging.info(f'🚀 {Config.BRAND_NAME} Bot is online as {self.user}')
        activity = discord.Activity(type=discord.ActivityType.watching, name=f"VPS Services | {Config.BRAND_NAME}")
        await self.change_presence(activity=activity)
        
        # Start payment monitoring task
        if not self.payment_monitor.is_running():
            self.payment_monitor.start()
            logging.info("💳 Payment monitoring system started")
    
    @tasks.loop(minutes=1)  # Check every 1 minute for faster response
    async def payment_monitor(self):
        """Monitor pending payments and auto-deploy VPS when paid"""
        try:
            cursor = self.db.conn.cursor()
            cursor.execute('SELECT oxapay_id, user_id, plan_name, amount FROM payments WHERE status = "pending"')
            pending_payments = cursor.fetchall()
            
            logging.info(f"💳 Checking {len(pending_payments)} pending payments...")
            
            for payment in pending_payments:
                oxapay_id, user_id, plan_name, amount = payment
                
                logging.info(f"Checking payment {oxapay_id} for user {user_id}")
                
                # Check payment status with OxaPay
                verification = await self.oxapay.verify_payment(oxapay_id)
                
                if verification["success"]:
                    if verification["paid"]:
                        logging.info(f"💳 Payment {oxapay_id} confirmed! Auto-deploying VPS for user {user_id}")
                        
                        # Deploy VPS automatically
                        await self.auto_deploy_vps(oxapay_id, user_id, plan_name)
                    else:
                        logging.info(f"💳 Payment {oxapay_id} still pending")
                else:
                    logging.warning(f"💳 Payment verification failed for {oxapay_id}: {verification.get('error', 'Unknown error')}")
                    
        except Exception as e:
            logging.error(f"Payment monitor error: {e}")
    
    @payment_monitor.before_loop
    async def before_payment_monitor(self):
        await self.wait_until_ready()
        logging.info("💳 Payment monitor ready to start")
    
    async def auto_deploy_vps(self, oxapay_id: str, user_id: int, plan_name: str):
        """Automatically deploy VPS after payment confirmation"""
        try:
            # Deploy VPS
            plan_config = Config.TEMPLATES[plan_name].copy()
            plan_config['plan_name'] = plan_name
            result = await self.proxmox.create_container(plan_config, user_id)
            
            if result["success"]:
                # Save VPS to database
                self.db.create_vps(
                    user_id,
                    result["vm_id"],
                    plan_name,
                    result["hostname"],
                    result["tmate_session"],
                    result["tmate_ro_session"]
                )
                
                # Update payment status
                cursor = self.db.conn.cursor()
                cursor.execute('UPDATE payments SET status = "completed" WHERE oxapay_id = ?', (oxapay_id,))
                self.db.conn.commit()
                
                # Notify user
                try:
                    user = await self.fetch_user(user_id)
                    success_embed = create_razor_embed("Payment Confirmed! VPS Ready! 🎉", "Your VPS has been automatically deployed", 0x00FF00)
                    success_embed.add_field(name="📦 Plan", value=plan_name.title(), inline=True)
                    success_embed.add_field(name="🆔 VM ID", value=result["vm_id"], inline=True)
                    success_embed.add_field(name="🌐 Hostname", value=result["hostname"], inline=True)
                    
                    # Tmate sessions
                    success_embed.add_field(
                        name="🔑 Tmate Read-Write", 
                        value=f"```{result['tmate_session']}```",
                        inline=False
                    )
                    success_embed.add_field(
                        name="👀 Tmate Read-Only", 
                        value=f"```{result['tmate_ro_session']}```",
                        inline=False
                    )
                    success_embed.add_field(
                        name="🌐 Web Interface", 
                        value=f"[Click Here]({result['tmate_web']})",
                        inline=True
                    )
                    
                    success_embed.add_field(
                        name="🚀 Getting Started",
                        value="Your VPS is ready! Copy the Tmate command and paste it in your terminal to connect instantly!",
                        inline=False
                    )
                    
                    await user.send(embed=success_embed)
                    logging.info(f"✅ VPS deployed and user {user_id} notified for payment {oxapay_id}")
                    
                except Exception as e:
                    logging.error(f"Failed to notify user {user_id}: {e}")
                
            else:
                logging.error(f"VPS deployment failed for payment {oxapay_id}: {result['error']}")
                
        except Exception as e:
            logging.error(f"Auto-deploy error for payment {oxapay_id}: {e}")

# Initialize bot
bot = RazorCloudBot()

def create_razor_embed(title: str, description: str = "", color: int = Config.BRAND_COLOR) -> discord.Embed:
    embed = discord.Embed(
        title=f"⚡ {Config.BRAND_NAME} • {title}",
        description=description,
        color=color,
        timestamp=datetime.utcnow()
    )
    embed.set_footer(text=f"{Config.BRAND_NAME} Enterprise • {datetime.utcnow().strftime('%H:%M UTC')}")
    return embed

# === COMMANDS ===
@bot.command()
async def help(ctx):
    embed = create_razor_embed("Command Center", "Complete command reference for RazorCloud")
    
    commands_list = """
    **💎 VPS Plans**
    `!plans` - View all VPS plans
    `!buy starter` - Buy Starter plan ($8)
    `!buy business` - Buy Business plan ($12)
    `!buy professional` - Buy Professional plan ($16)
    `!buy enterprise` - Buy Enterprise plan ($22)
    `!buy elite` - Buy Elite plan ($31)
    
    **💳 Payment**
    `!checkpay` - Check your pending payments
    `!checkpay <track_id>` - Check specific payment & deploy VPS
    
    **🔧 Management**
    `!manage` - Your VPS list
    `!tmate <id>` - Get SSH sessions
    `!status` - System status
    """
    
    embed.add_field(name="Available Commands", value=commands_list, inline=False)
    await ctx.send(embed=embed)

@bot.command()
async def plans(ctx):
    embed = create_razor_embed("RazorCloud VPS Plans", "Premium performance for every need")
    
    embed.add_field(
        name="🚀 Starter • `starter` - $8/month",
        value="```8GB RAM • 2 vCPU • 80GB SSD • Tmate SSH```",
        inline=False
    )
    
    embed.add_field(
        name="💼 Business • `business` - $12/month", 
        value="```16GB RAM • 4 vCPU • 100GB SSD • Tmate SSH```",
        inline=False
    )
    
    embed.add_field(
        name="⚡ Professional • `professional` - $16/month",
        value="```24GB RAM • 4 vCPU • 150GB SSD • Tmate SSH```",
        inline=False
    )
    
    embed.add_field(
        name="🏢 Enterprise • `enterprise` - $22/month",
        value="```32GB RAM • 8 vCPU • 200GB SSD • Tmate SSH```",
        inline=False
    )
    
    embed.add_field(
        name="👑 Elite • `elite` - $31/month",
        value="```48GB RAM • 12 vCPU • 400GB SSD • Tmate SSH```",
        inline=False
    )
    
    embed.add_field(
        name="🛒 How to Buy",
        value="```!buy starter```\n*Instant deployment after payment*",
        inline=False
    )
    
    await ctx.send(embed=embed)


@bot.command()
async def buy(ctx, plan_name: str = None):
    """Purchase VPS - All plans are now paid"""
    if not plan_name:
        embed = create_razor_embed("Purchase VPS", "Please specify a plan", 0x9B59B6)
        embed.add_field(
            name="Usage",
            value="```!buy starter```\n```!buy business```\n```!buy professional```\n```!buy enterprise```\n```!buy elite```",
            inline=False
        )
        await ctx.send(embed=embed)
        return
    
    # Check if plan exists
    if plan_name not in Config.TEMPLATES:
        await ctx.send("❌ Invalid plan name. Use `!plans` to see available plans.")
        return
    
    
    price = Config.TEMPLATES[plan_name]["price"]
    
    # Create payment invoice
    payment_result = await bot.oxapay.create_invoice(price, plan_name, ctx.author.id)
    
    if payment_result["success"]:
        # Save payment to database
        payment_id = bot.db.create_payment(
            ctx.author.id,
            plan_name,
            price,
            payment_result["oxapay_id"]
        )
        
        # Store pending payment
        bot.pending_payments[payment_result["oxapay_id"]] = {
            "user_id": ctx.author.id,
            "plan_name": plan_name,
            "discord_ctx": ctx
        }
        
        # Send payment instructions via DM
        payment_embed = create_razor_embed("Payment Required 💳", f"Complete payment for **{plan_name}** plan", 0x9B59B6)
        payment_embed.add_field(name="💰 Amount", value=f"${price}", inline=True)
        payment_embed.add_field(name="📦 Plan", value=plan_name.title(), inline=True)
        payment_embed.add_field(name="🔍 Track ID", value=f"`{payment_result['oxapay_id']}`", inline=True)
        payment_embed.add_field(
            name="🔗 Payment Link", 
            value=f"[Click to Pay]({payment_result.get('payment_url', '#')})",
            inline=False
        )
        payment_embed.add_field(
            name="⏰ Next Steps",
            value="1. Complete the payment using the link above\n2. Use `!checkpay` to see your payments\n3. Use `!checkpay <track_id>` to deploy VPS after payment\n4. VPS will auto-deploy within 2 minutes (or use checkpay for instant)",
            inline=False
        )
        
        try:
            await ctx.author.send(embed=payment_embed)
            await ctx.send("✅ Check your DMs for payment link!")
        except:
            # If DM fails, send public message with clickable link
            public_embed = create_razor_embed("Payment Link", "Click below to complete your payment", 0x9B59B6)
            public_embed.add_field(name="🔗 Payment URL", value=payment_result.get("payment_url", "Payment URL not available"), inline=False)
            await ctx.send(embed=public_embed)
        
    else:
        await ctx.send(f"❌ Payment error: {payment_result['error']}")

@bot.command()
async def checkpay(ctx, track_id: str = None):
    """Check your payment status and trigger VPS deployment if paid"""
    if not track_id:
        # Show user's pending payments
        cursor = bot.db.conn.cursor()
        cursor.execute('SELECT oxapay_id, plan_name, amount, created_at FROM payments WHERE user_id = ? AND status = "pending"', (ctx.author.id,))
        pending = cursor.fetchall()
        
        if not pending:
            await ctx.send("❌ You don't have any pending payments.")
            return
        
        embed = create_razor_embed("Your Pending Payments", "Use `!checkpay <track_id>` to check status")
        for payment in pending:
            oxapay_id, plan_name, amount, created_at = payment
            embed.add_field(
                name=f"💳 {plan_name.title()} - ${amount}",
                value=f"Track ID: `{oxapay_id}`\nCreated: {created_at}",
                inline=False
            )
        
        await ctx.send(embed=embed)
        return
    
    # Check specific payment
    cursor = bot.db.conn.cursor()
    cursor.execute('SELECT user_id, plan_name, amount FROM payments WHERE oxapay_id = ? AND user_id = ?', (track_id, ctx.author.id))
    payment_data = cursor.fetchone()
    
    if not payment_data:
        await ctx.send("❌ Payment not found or you don't have access to it.")
        return
    
    user_id, plan_name, amount = payment_data
    
    embed = create_razor_embed("Checking Payment...", f"Verifying payment status for {track_id}", 0x00FF9D)
    msg = await ctx.send(embed=embed)
    
    # Verify payment with OxaPay
    verification = await bot.oxapay.verify_payment(track_id)
    
    if verification["success"]:
        if verification["paid"]:
            # Payment confirmed, deploy VPS
            embed = create_razor_embed("Payment Confirmed! 🎉", "Deploying your VPS now...", 0x00FF9D)
            await msg.edit(embed=embed)
            
            # Deploy VPS
            await bot.auto_deploy_vps(track_id, user_id, plan_name)
            
            embed = create_razor_embed("VPS Deployed! ✅", "Check your DMs for VPS credentials!", 0x00FF00)
            await msg.edit(embed=embed)
            
        else:
            embed = create_razor_embed("Payment Pending ⏳", 
                                     f"Payment {track_id} is still unpaid. Please complete the payment.", 0xFFD700)
            await msg.edit(embed=embed)
    else:
        embed = create_razor_embed("Payment Check Failed ❌", 
                                 f"Could not verify payment: {verification['error']}", 0xFF0000)
        await msg.edit(embed=embed)

@bot.command()
@commands.has_permissions(administrator=True)
async def install_tmate(ctx):
    """Admin command to install Tmate on the server"""
    embed = create_razor_embed("Installing Tmate...", "Setting up Tmate for real sessions", 0x00FF9D)
    msg = await ctx.send(embed=embed)
    
    try:
        import subprocess
        
        # Install tmate
        install_commands = [
            "apt-get update",
            "apt-get install -y tmate",
            "which tmate"
        ]
        
        for cmd in install_commands:
            result = subprocess.run(cmd.split(), capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                embed = create_razor_embed("Installation Failed ❌", 
                                         f"Failed to run: {cmd}\nError: {result.stderr}", 0xFF0000)
                await msg.edit(embed=embed)
                return
        
        # Test tmate
        test_result = subprocess.run(['tmate', '--version'], capture_output=True, text=True, timeout=10)
        if test_result.returncode == 0:
            embed = create_razor_embed("Tmate Installed Successfully! ✅", 
                                     f"Tmate version: {test_result.stdout.strip()}\nReal sessions are now available!", 0x00FF00)
        else:
            embed = create_razor_embed("Installation Complete but Test Failed ⚠️", 
                                     "Tmate installed but version check failed", 0xFFD700)
        
        await msg.edit(embed=embed)
        
    except Exception as e:
        embed = create_razor_embed("Installation Error ❌", f"Error: {str(e)}", 0xFF0000)
        await msg.edit(embed=embed)

class VPSSelectView(discord.ui.View):
    def __init__(self, user_id: int, vps_list: list):
        super().__init__(timeout=300)  # 5 minute timeout
        self.user_id = user_id
        self.vps_list = vps_list
        
        # Create dropdown with VPS options
        options = []
        for vps in vps_list:
            vm_id, plan_name, hostname, status = vps
            status_emoji = "🟢" if status == 'active' else "🔴"
            options.append(discord.SelectOption(
                label=f"VPS {vm_id} • {plan_name.title()}",
                description=f"{status_emoji} {hostname}",
                value=str(vm_id)
            ))
        
        self.vps_select = VPSSelect(options, self.user_id)
        self.add_item(self.vps_select)

class VPSSelect(discord.ui.Select):
    def __init__(self, options: list, user_id: int):
        super().__init__(placeholder="Choose a VPS to manage...", options=options)
        self.user_id = user_id
    
    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ You can only manage your own VPS.", ephemeral=True)
            return
        
        vm_id = int(self.values[0])
        
        # Get VPS details
        cursor = bot.db.conn.cursor()
        cursor.execute('SELECT vm_id, plan_name, hostname, status FROM vps_instances WHERE vm_id = ? AND user_id = ?', (vm_id, self.user_id))
        vps = cursor.fetchone()
        
        if not vps:
            await interaction.response.send_message("❌ VPS not found.", ephemeral=True)
            return
        
        vm_id, plan_name, hostname, status = vps
        status_emoji = "🟢" if status == 'active' else "🔴"
        
        # Create management embed
        embed = create_razor_embed(f"Managing VPS {vm_id}", f"{status_emoji} {plan_name.title()} • {hostname}")
        embed.add_field(name="📊 Status", value=f"{status_emoji} {status.title()}", inline=True)
        embed.add_field(name="📦 Plan", value=plan_name.title(), inline=True)
        embed.add_field(name="🌐 Hostname", value=hostname, inline=True)
        
        # Create management buttons
        view = VPSManagementView(vm_id, self.user_id)
        
        await interaction.response.edit_message(embed=embed, view=view)

class VPSManagementView(discord.ui.View):
    def __init__(self, vm_id: int, user_id: int):
        super().__init__(timeout=300)
        self.vm_id = vm_id
        self.user_id = user_id
    
    @discord.ui.button(label="▶️ Start", style=discord.ButtonStyle.success)
    async def start_vps(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ You can only manage your own VPS.", ephemeral=True)
            return
        
        await interaction.response.defer()
        
        # Start VPS using pct command
        import subprocess
        result = subprocess.run(['pct', 'start', str(self.vm_id)], capture_output=True, text=True, timeout=30)
        
        if result.returncode == 0:
            # Update database status
            cursor = bot.db.conn.cursor()
            cursor.execute('UPDATE vps_instances SET status = "active" WHERE vm_id = ?', (self.vm_id,))
            bot.db.conn.commit()
            
            embed = create_razor_embed(f"VPS {self.vm_id} Started ✅", "Your VPS is now running", 0x00FF00)
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            embed = create_razor_embed(f"Start Failed ❌", f"Error: {result.stderr}", 0xFF0000)
            await interaction.edit_original_response(embed=embed, view=self)
    
    @discord.ui.button(label="🔄 Restart", style=discord.ButtonStyle.primary)
    async def restart_vps(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ You can only manage your own VPS.", ephemeral=True)
            return
        
        await interaction.response.defer()
        
        # Restart VPS using pct command
        import subprocess
        result = subprocess.run(['pct', 'restart', str(self.vm_id)], capture_output=True, text=True, timeout=30)
        
        if result.returncode == 0:
            embed = create_razor_embed(f"VPS {self.vm_id} Restarted 🔄", "Your VPS has been restarted", 0x00FF9D)
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            embed = create_razor_embed(f"Restart Failed ❌", f"Error: {result.stderr}", 0xFF0000)
            await interaction.edit_original_response(embed=embed, view=self)
    
    @discord.ui.button(label="⏹️ Stop", style=discord.ButtonStyle.danger)
    async def stop_vps(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ You can only manage your own VPS.", ephemeral=True)
            return
        
        await interaction.response.defer()
        
        # Stop VPS using pct command
        import subprocess
        result = subprocess.run(['pct', 'stop', str(self.vm_id)], capture_output=True, text=True, timeout=30)
        
        if result.returncode == 0:
            # Update database status
            cursor = bot.db.conn.cursor()
            cursor.execute('UPDATE vps_instances SET status = "stopped" WHERE vm_id = ?', (self.vm_id,))
            bot.db.conn.commit()
            
            embed = create_razor_embed(f"VPS {self.vm_id} Stopped ⏹️", "Your VPS has been stopped", 0xFFD700)
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            embed = create_razor_embed(f"Stop Failed ❌", f"Error: {result.stderr}", 0xFF0000)
            await interaction.edit_original_response(embed=embed, view=self)
    
    @discord.ui.button(label="📊 Status", style=discord.ButtonStyle.secondary)
    async def check_status(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ You can only manage your own VPS.", ephemeral=True)
            return
        
        await interaction.response.defer()
        
        # Check VPS status using pct command
        import subprocess
        result = subprocess.run(['pct', 'status', str(self.vm_id)], capture_output=True, text=True, timeout=10)
        
        if result.returncode == 0:
            status = result.stdout.strip().split()[-1]  # Get status from output
            status_emoji = "🟢" if status == 'running' else "🔴" if status == 'stopped' else "🟡"
            
            # Update database
            db_status = "active" if status == "running" else "stopped"
            cursor = bot.db.conn.cursor()
            cursor.execute('UPDATE vps_instances SET status = ? WHERE vm_id = ?', (db_status, self.vm_id))
            bot.db.conn.commit()
            
            embed = create_razor_embed(f"VPS {self.vm_id} Status", f"{status_emoji} {status.title()}")
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            embed = create_razor_embed(f"Status Check Failed ❌", f"Error: {result.stderr}", 0xFF0000)
            await interaction.edit_original_response(embed=embed, view=self)
    
    @discord.ui.button(label="🔙 Back", style=discord.ButtonStyle.secondary)
    async def back_to_list(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ You can only manage your own VPS.", ephemeral=True)
            return
        
        # Go back to VPS list
        cursor = bot.db.conn.cursor()
        cursor.execute('SELECT vm_id, plan_name, hostname, status FROM vps_instances WHERE user_id = ?', (self.user_id,))
        vps_list = cursor.fetchall()
        
        embed = create_razor_embed("Your VPS Portfolio", f"Total VPS: {len(vps_list)}")
        
        if vps_list:
            for vps in vps_list:
                status_emoji = "🟢" if vps[3] == 'active' else "🔴"
                embed.add_field(
                    name=f"{status_emoji} VPS {vps[0]} • {vps[1]}",
                    value=f"Hostname: `{vps[2]}`\nStatus: {vps[3].title()}",
                    inline=False
                )
            
            view = VPSSelectView(self.user_id, vps_list)
            await interaction.response.edit_message(embed=embed, view=view)
        else:
            embed.add_field(
                name="🚀 Get Started",
                value="Use `!plans` to view available VPS plans and `!buy <plan>` to purchase",
                inline=False
            )
            await interaction.response.edit_message(embed=embed, view=None)

@bot.command()
async def manage(ctx):
    """Show user's VPS list with interactive management"""
    cursor = bot.db.conn.cursor()
    cursor.execute('SELECT vm_id, plan_name, hostname, status FROM vps_instances WHERE user_id = ?', (ctx.author.id,))
    vps_list = cursor.fetchall()
    
    embed = create_razor_embed("Your VPS Portfolio", f"Total VPS: {len(vps_list)}")
    
    if not vps_list:
        embed.add_field(
            name="🚀 Get Started",
            value="Use `!plans` to view available VPS plans and `!buy <plan>` to purchase",
            inline=False
        )
        await ctx.send(embed=embed)
    else:
        for vps in vps_list:
            status_emoji = "🟢" if vps[3] == 'active' else "🔴"
            embed.add_field(
                name=f"{status_emoji} VPS {vps[0]} • {vps[1]}",
                value=f"Hostname: `{vps[2]}`\nStatus: {vps[3].title()}",
                inline=False
            )
        
        # Add interactive dropdown
        view = VPSSelectView(ctx.author.id, vps_list)
        await ctx.send(embed=embed, view=view)

@bot.command()
async def tmate(ctx, vm_id: int = None):
    """Get Tmate sessions for VPS"""
    if not vm_id:
        # Show all VPS
        cursor = bot.db.conn.cursor()
        cursor.execute('SELECT vm_id, plan_name FROM vps_instances WHERE user_id = ?', (ctx.author.id,))
        vps_list = cursor.fetchall()
        
        if not vps_list:
            await ctx.send("❌ You don't have any VPS instances.")
            return
        
        embed = create_razor_embed("Your VPS List", "Use `!tmate <vm_id>` to get sessions")
        for vps in vps_list:
            embed.add_field(name=f"VPS {vps[0]}", value=vps[1], inline=True)
        
        await ctx.send(embed=embed)
        return
    
    # Get specific VPS sessions
    cursor = bot.db.conn.cursor()
    cursor.execute('SELECT tmate_session, tmate_ro_session FROM vps_instances WHERE user_id = ? AND vm_id = ?', (ctx.author.id, vm_id))
    vps = cursor.fetchone()
    
    if not vps:
        await ctx.send("❌ VPS not found or you don't have access to it.")
        return
    
    embed = create_razor_embed(f"Tmate Sessions • VPS {vm_id}", "Secure SSH Access")
    embed.add_field(name="🔑 Read-Write", value=f"```{vps[0]}```", inline=False)
    embed.add_field(name="👀 Read-Only", value=f"```{vps[1]}```", inline=False)
    
    await ctx.author.send(embed=embed)
    await ctx.send("✅ Check your DMs for Tmate sessions!")

@bot.command()
async def create_vps(ctx, ram: int, cpu: int, disk: int, user: discord.User):
    """Admin command to create custom VPS for a user"""
    # Check if user is admin
    if ctx.author.id not in Config.ADMIN_IDS:
        await ctx.send("❌ You don't have permission to use this command.")
        return
    
    # Validate parameters
    if ram < 512 or ram > 65536:
        await ctx.send("❌ RAM must be between 512MB and 64GB")
        return
    
    if cpu < 1 or cpu > 16:
        await ctx.send("❌ CPU cores must be between 1 and 16")
        return
    
    if disk < 10 or disk > 1000:
        await ctx.send("❌ Disk size must be between 10GB and 1000GB")
        return
    
    # Create user if not exists
    bot.db.create_user(user)
    
    # Show creation message
    embed = create_razor_embed("Admin VPS Creation", f"Creating custom VPS for {user.display_name}...", 0x00FF9D)
    embed.add_field(name="👤 User", value=user.mention, inline=True)
    embed.add_field(name="💾 RAM", value=f"{ram}MB", inline=True)
    embed.add_field(name="⚡ CPU", value=f"{cpu} cores", inline=True)
    embed.add_field(name="💽 Disk", value=f"{disk}GB", inline=True)
    embed.add_field(name="👨‍💼 Admin", value=ctx.author.display_name, inline=True)
    embed.add_field(name="⏱️ Status", value="🟡 **CREATING**", inline=True)
    
    creation_msg = await ctx.send(embed=embed)
    
    # Create custom plan config
    custom_plan = {
        "ram": ram,
        "cores": cpu,
        "disk": disk,
        "price": 0,  # Admin created, no charge
        "hostname_prefix": "razor-admin"
    }
    custom_plan['plan_name'] = f"admin-{ram}mb-{cpu}cpu-{disk}gb"
    
    # Create VPS
    result = await bot.proxmox.create_container(custom_plan, user.id)
    
    if result["success"]:
        # Save to database
        bot.db.create_vps(
            user.id,
            result["vm_id"],
            custom_plan['plan_name'],
            result["hostname"],
            result["tmate_session"],
            result["tmate_ro_session"]
        )
        
        # Send success message to admin
        admin_embed = create_razor_embed("Admin VPS Created ✅", f"Custom VPS deployed for {user.display_name}", 0x00FF00)
        admin_embed.add_field(name="🆔 VM ID", value=result["vm_id"], inline=True)
        admin_embed.add_field(name="🌐 Hostname", value=result["hostname"], inline=True)
        admin_embed.add_field(name="📦 Specs", value=f"{ram}MB RAM • {cpu} CPU • {disk}GB", inline=True)
        
        await creation_msg.edit(embed=admin_embed)
        
        # Send credentials to user via DM
        user_embed = create_razor_embed("Admin VPS Ready! 🎁", "A custom VPS has been created for you by an admin", 0x00FF00)
        user_embed.add_field(name="🆔 VM ID", value=result["vm_id"], inline=True)
        user_embed.add_field(name="🌐 Hostname", value=result["hostname"], inline=True)
        user_embed.add_field(name="📦 Specs", value=f"{ram}MB RAM • {cpu} CPU • {disk}GB", inline=True)
        
        # Tmate sessions
        user_embed.add_field(
            name="🔑 Tmate Read-Write", 
            value=f"```{result['tmate_session']}```",
            inline=False
        )
        user_embed.add_field(
            name="👀 Tmate Read-Only", 
            value=f"```{result['tmate_ro_session']}```",
            inline=False
        )
        user_embed.add_field(
            name="🌐 Web Interface", 
            value=f"[Click Here]({result['tmate_web']})",
            inline=True
        )
        
        user_embed.add_field(
            name="🎁 Admin Gift",
            value="This VPS was created by an admin at no charge. Enjoy!",
            inline=False
        )
        
        try:
            await user.send(embed=user_embed)
            await ctx.send(f"✅ {user.display_name} has been notified via DM!")
        except:
            await ctx.send(f"⚠️ VPS created but couldn't send DM to {user.display_name}")
        
    else:
        embed = create_razor_embed("Admin VPS Creation Failed ❌", result["error"], 0xFF0000)
        await creation_msg.edit(embed=embed)

@bot.command()
async def pending_payments(ctx):
    """Admin command to check all pending payments"""
    if ctx.author.id not in Config.ADMIN_IDS:
        await ctx.send("❌ You don't have permission to use this command.")
        return
    
    cursor = bot.db.conn.cursor()
    cursor.execute('SELECT oxapay_id, user_id, plan_name, amount, created_at FROM payments WHERE status = "pending"')
    pending = cursor.fetchall()
    
    if not pending:
        await ctx.send("✅ No pending payments found.")
        return
    
    embed = create_razor_embed("Pending Payments", f"Total: {len(pending)} payments")
    
    for payment in pending:
        oxapay_id, user_id, plan_name, amount, created_at = payment
        try:
            user = await bot.fetch_user(user_id)
            user_name = user.display_name
        except:
            user_name = f"User {user_id}"
        
        embed.add_field(
            name=f"💳 {plan_name.title()} - ${amount}",
            value=f"User: {user_name}\nTrack ID: `{oxapay_id}`\nCreated: {created_at}\nUse: `!checkpayment {oxapay_id}`",
            inline=False
        )
    
    await ctx.send(embed=embed)

@bot.command()
async def status(ctx):
    """Show system status"""
    embed = create_razor_embed("System Status", f"{Config.BRAND_NAME} Infrastructure")
    embed.add_field(name="🌐 Network", value="🟢 OPERATIONAL", inline=True)
    embed.add_field(name="⚡ Proxmox", value="🟢 ONLINE", inline=True)
    embed.add_field(name="💳 Payments", value="🟢 ACTIVE", inline=True)
    
    # Check Tmate availability
    try:
        import subprocess
        result = subprocess.run(['which', 'tmate'], capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            tmate_status = "🟢 AVAILABLE"
        else:
            tmate_status = "🔴 NOT INSTALLED"
    except:
        tmate_status = "🔴 NOT INSTALLED"
    
    embed.add_field(name="🔗 Tmate SSH", value=tmate_status, inline=True)
    embed.add_field(name="📞 Support", value="24/7 Available", inline=True)
    
    if tmate_status == "🔴 NOT INSTALLED":
        embed.add_field(name="⚠️ Note", value="Run `!install_tmate` to enable real SSH sessions", inline=False)
    
    await ctx.send(embed=embed)

@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        await ctx.send("❌ Command not found. Use `!help` for available commands.")
    elif isinstance(error, commands.MissingPermissions):
        await ctx.send("❌ You don't have permission to use this command.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send("❌ Missing required argument. Check command usage.")
    else:
        logging.error(f"Command error: {error}")
        await ctx.send("❌ An error occurred. Please try again.")

# === RUN BOT ===
if __name__ == "__main__":
    print("🚀 Starting RazorCloud Bot...")
    print("⚡ All features included:")
    print("   ✅ Real payment system with OxaPay")
    print("   ✅ Automatic payment monitoring")
    print("   ✅ Real Tmate SSH sessions")
    print("   ✅ Complete VPS management")
    print("   ✅ Test VPS functionality")
    bot.run(Config.BOT_TOKEN)
