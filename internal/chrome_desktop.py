# Copyright 2019 WebPageTest LLC.
# Copyright 2017 Google Inc.
# Copyright 2020 Catchpoint Systems Inc.
# Use of this source code is governed by the Polyform Shield 1.0.0 license that can be
# found in the LICENSE.md file.
"""Logic for controlling a desktop Chrome browser"""
import atexit
import gzip
import logging
import os
import platform
import subprocess
import shutil
import threading
import time
from .desktop_browser import DesktopBrowser, SET_ORANGE
from .devtools_browser import DevtoolsBrowser
from .support.netlog import Netlog
try:
    import ujson as json
except BaseException:
    import json

CHROME_COMMAND_LINE_OPTIONS = [
    '--allow-running-insecure-content',
    '--disable-background-networking',
    '--disable-background-timer-throttling',
    '--disable-backgrounding-occluded-windows',
    '--disable-breakpad',
    '--disable-client-side-phishing-detection',
    '--disable-component-update',
    '--disable-default-apps',
    '--disable-domain-reliability',
    '--disable-fetching-hints-at-navigation-start',
    '--disable-hang-monitor',
    '--disable-ipc-flooding-protection',
    '--disable-prompt-on-repost',
    '--disable-renderer-backgrounding',
    '--disable-site-isolation-trials',
    '--disable-sync',
    '--metrics-recording-only',
    '--mute-audio',
    '--new-window',
    '--no-default-browser-check',
    '--no-first-run',
    '--password-store=basic',
    '--use-mock-keychain',
    '--propagate-iph-for-testing',
    '--disable-search-engine-choice-screen',
]

HOST_RULES = [
    '"MAP android.clients.google.com 127.0.0.1"',
    '"MAP cache.pack.google.com 127.0.0.1"',
    '"MAP clients1.google.com 127.0.0.1"',
    '"MAP edge.microsoft.com 127.0.0.1"',
    '"MAP laptop-updates.brave.com 127.0.0.1"',
    '"MAP offlinepages-pa.googleapis.com 127.0.0.1"',
    '"MAP optimizationguide-pa.googleapis.com 127.0.0.1"',
    '"MAP redirector.gvt1.com 127.0.0.1"',
    '"MAP update.googleapis.com 127.0.0.1"',
]

ENABLE_CHROME_FEATURES = [
    'BrowsingTopics',
    'InterestGroupStorage',
    'PrivacySandboxAdsAPIsOverride',
]

DISABLE_CHROME_FEATURES = [
    'AutofillServerCommunication',
    'CalculateNativeWinOcclusion',
    'HeavyAdPrivacyMitigations',
    'InterestFeedContentSuggestions',
    'MediaRouter',
    'OfflinePagesPrefetching',
    'OptimizationHints',
    'SidePanelPinning',
    'Translate',
    # Disable noisy Edge features
    'msAutofillEdgeCoupons',
    'msShoppingTrigger',
    'msEdgeShoppingUI',
    'msEntityExtraction',
    'msEntityExtractionProactive',
    'msWebAssist',
]

ENABLE_BLINK_FEATURES = [
]

class ChromeDesktop(DesktopBrowser, DevtoolsBrowser):
    """Desktop Chrome"""
    _policy_installed = False
    _policy_atexit_registered = False
    _policy_lock = threading.Lock()

    def __init__(self, path, options, job):
        self.options = options
        DesktopBrowser.__init__(self, path, options, job)
        self.use_screen_recording = bool(getattr(options, 'screenrecording', False))
        use_devtools_video = False if self.use_screen_recording else (self.job['capture_display'] is None)
        DevtoolsBrowser.__init__(self, options, job, use_devtools_video=use_devtools_video)
        self.start_page = 'http://127.0.0.1:8888/orange.html'
        self.connected = False
        self.is_chrome = True
        self.netlog_fifo = None
        self.netlog_fp = None
        self.netlog_lock = threading.Lock()
        self.netlog_header = None
        self.netlog_thread = None
        self.netlog = None
        self.netlog_out = None
        self.netlog_event_count = 0

    def shutdown(self):
        """Shutdown the agent cleanly but mid-test"""
        DevtoolsBrowser.shutdown(self)
        DesktopBrowser.shutdown(self)

    def launch(self, job, task):
        """Launch the browser"""
        if not getattr(self.options, 'local_cli', False):
            self.install_policy()
        args = list(CHROME_COMMAND_LINE_OPTIONS)
        features = list(ENABLE_CHROME_FEATURES)
        disable_features = list(DISABLE_CHROME_FEATURES)
        host_rules = list(HOST_RULES)
        if 'host_rules' in task:
            host_rules.extend(task['host_rules'])
        args.append('--host-resolver-rules=' + ','.join(host_rules))
        args.extend(['--window-position="0,0"',
                     '--window-size="{0:d},{1:d}"'.format(task['width'], task['height'])])
        args.append('--remote-debugging-port={0:d}'.format(task['port']))
        if 'ignoreSSL' in job and job['ignoreSSL']:
            args.append('--ignore-certificate-errors')
        using_fifo = False
        if platform.system() in ["Linux", "Darwin"]:
            # Stream the netlog to a pipe that we can read in realtime on Linux
            self.netlog_fifo = os.path.join(job['test_shared_dir'], 'netlog.fifo')
            try:            
                os.mkfifo(self.netlog_fifo, mode=0o777)
                self.netlog_thread = threading.Thread(target=self.stream_netlog)
                self.netlog_thread.start()
                args.append('--log-net-log="{0}"'.format(self.netlog_fifo))
                using_fifo = True
                job['streaming_netlog'] = True
            except Exception:
                logging.exception('Error creating netlog fifo')
        if using_fifo:
            args.append('--net-log-capture-mode=Everything')
        else:
            args.append('--net-log-capture-mode=IncludeSensitive')
        if not using_fifo and 'netlog' in job and job['netlog']:
            netlog_file = os.path.join(task['dir'], task['prefix']) + '_netlog.txt'
            args.append('--log-net-log="{0}"'.format(netlog_file))
        if 'profile' in task:
            args.append('--user-data-dir="{0}"'.format(task['profile']))
            self.setup_prefs(task['profile'])
        if self.options.xvfb or (getattr(self.options, 'headless', False) and platform.system() == 'Linux'):
            args.append('--disable-gpu')
        if self.options.dockerized:
            args.append('--no-sandbox')
        if platform.system() == "Linux":
            args.append('--disable-setuid-sandbox')
            args.append('--disable-dev-shm-usage')
        if not getattr(self.options, 'nothrottle', False) and \
                (job.get('dtShaper') or getattr(self.options, 'shaper', None) == 'chrome'):
            features.append('SocketLayerNetworkThrottling')
        if len(features):
            args.append('--enable-features=' + ','.join(features))
        if len(ENABLE_BLINK_FEATURES):
            args.append('--enable-blink-features=' + ','.join(ENABLE_BLINK_FEATURES))
        if task['running_lighthouse'] or getattr(self.options, 'headless', False):
            args.append('--headless=new')
        
        if 'extensions' in job:
            extensions = job['extensions'].split(',')
            extensions_dir = os.path.join(job['persistent_dir'], 'extensions')
            paths = ''
            for extension in extensions:
                extension = extension.strip()
                if extension.isalnum():
                    extension_dir = os.path.join(extensions_dir, extension)
                    if os.path.exists(extension_dir):
                        if paths:
                            paths += ','
                        paths += extension_dir
                    else:
                        self.task['error'] = 'Missing extension: ' + extension
            if paths:
                args.append('--load-extension="{}"'.format(paths))

        # Disable site isolation if emulating mobile. It is disabled on
        # actual mobile Chrome (and breaks Chrome's CPU throttling)
        if 'mobile' in job and job['mobile']:
            disable_features.extend(['IsolateOrigins',
                                     'site-per-process'])
        elif 'throttle_cpu' in self.job and self.job['throttle_cpu'] > 1:
            disable_features.extend(['IsolateOrigins',
                                     'site-per-process'])
        args.append('--disable-features=' + ','.join(disable_features))

        if self.path.find(' ') > -1:
            command_line = '"{0}"'.format(self.path)
        else:
            command_line = self.path
        self.sanitize_shell_args(args)
        command_line += ' ' + ' '.join(args)
        if 'addCmdLine' in job:
            command_line += ' ' + self.sanitize_shell_string(job['addCmdLine'])
        command_line += ' ' + 'about:blank'
        # re-try launching and connecting a few times if necessary
        connected = False
        count = 0
        while not connected and count < 3:
            count += 1
            DesktopBrowser.launch_browser(self, command_line)
            if 'extensions' in job:
                DesktopBrowser.wait_for_idle(self)
            if DevtoolsBrowser.connect(self, task):
                connected = True
            elif count < 3:
                DesktopBrowser.stop(self, job, task)
                if 'error' in task and task['error'] is not None:
                    task['error'] = None
                    task['soft_error'] = False
                # try launching the browser with no command-line options to
                # do any one-time startup initialization
                if count == 1 and not getattr(self.options, 'headless', False) and not getattr(self.options, 'local_cli', False):
                    bare_options = ['--disable-gpu']
                    if self.options.dockerized:
                        bare_options.append('--no-sandbox')
                    if platform.system() == "Linux":
                        bare_options.append('--disable-setuid-sandbox')
                    logging.debug('Launching browser with no options for configuration')
                    relaunch = '"{0}"'.format(self.path) + ' ' + ' '.join(bare_options)
                    DesktopBrowser.launch_browser(self, relaunch)
                    time.sleep(30)
                    DesktopBrowser.stop(self, job, task)
                time.sleep(10)
        if connected:
            self.connected = True
            self.profile_start('chrome.post_launch')
            self.profile_start('chrome.idle1')
            DesktopBrowser.wait_for_idle(self)
            self.profile_end('chrome.idle1')
            if not task['running_lighthouse']:
                self.profile_start('chrome.prepare_browser')
                DevtoolsBrowser.prepare_browser(self, task)
                self.profile_end('chrome.prepare_browser')
                self.profile_start('chrome.start_page')
                DevtoolsBrowser.navigate(self, self.start_page)
                self.profile_end('chrome.start_page')
                # When throttling the CPU, Chrome sits in a busy loop so ony apply a short idle wait
                self.profile_start('chrome.idle2')
                DesktopBrowser.wait_for_idle(self, 2)
                self.profile_end('chrome.idle2')
            self.profile_end('chrome.post_launch')

    def stream_netlog(self):
        """Read the netlog fifo in a background thread"""
        fp = open(self.netlog_fifo, 'rt', encoding='utf-8')
        with self.netlog_lock:
            self.netlog_fp = fp
        if self.netlog_fp:
            logging.debug('Netlog fifo connected...')
            with self.netlog_lock:
                self.netlog_header = []
            events_started = False
            for line in self.netlog_fp:
                line = line.strip()
                try:
                    with self.netlog_lock:
                        if events_started:
                            if self.recording and line.startswith('{'):
                                self.netlog_event_count += 1
                                line = line.strip(', ')
                                if self.netlog_out:
                                    if self.netlog_event_count > 1:
                                        self.netlog_out.write(",")
                                    self.netlog_out.write("\n")
                                    self.netlog_out.write(line)
                                if self.netlog:
                                    event = json.loads(line)
                                    self.netlog.add_event(event)
                        elif line.startswith('{"constants":'):
                            self.netlog_header.append(line)
                            if self.netlog_out:
                                self.netlog_out.write(line)
                                self.netlog_out.write("\n")
                            if self.netlog:
                                raw = json.loads(line.strip(', ') + '}')
                                if raw and 'constants' in raw:
                                    self.netlog.set_constants(raw['constants'])
                        elif line.startswith('"events": ['):
                            self.netlog_header.append(line)
                            if self.netlog_out:
                                self.netlog_out.write(line)
                            events_started = True
                except Exception:
                    logging.exception('Error processing netlog event')
            logging.debug('Netlog streaming thread exiting')

    def run_task(self, task):
        """Run an individual test"""
        if self.connected:
            DevtoolsBrowser.run_task(self, task)

    def alert_size(self, _alert_config, _task_dir, _prefix):
        '''Checks the agents file size and alert on certain percentage over avg byte size'''               
        self.alert_desktop_results(_alert_config, 'Chrome', _task_dir, _prefix)

    def execute_js(self, script):
        """Run javascipt"""
        return DevtoolsBrowser.execute_js(self, script)

    def stop(self, job, task):
        if self.connected:
            DevtoolsBrowser.disconnect(self)
        DesktopBrowser.stop(self, job, task)
        # Make SURE the chrome processes are gone
        if platform.system() == "Linux" and not getattr(self.options, 'local_cli', False):
            subprocess.call(['killall', '-9', 'chrome'])
        unblock_fifo = False
        with self.netlog_lock:
            if self.netlog_fp is not None:
                self.netlog_fp.close()
                self.netlog_fp = None
            elif self.netlog_thread is not None and self.netlog_fifo is not None:
                unblock_fifo = True
        if unblock_fifo:
            try:
                fd = os.open(self.netlog_fifo, os.O_WRONLY | os.O_NONBLOCK)
                os.close(fd)
            except OSError:
                pass
        if self.netlog_thread is not None:
            try:
                self.netlog_thread.join(30)
            except Exception:
                logging.exception('Error terminating netlog thread')
        self.netlog_thread = None
        if self.netlog_fifo is not None:
            try:
                os.unlink(self.netlog_fifo)
            except Exception:
                logging.debug('Error closing netlog fifo')
            self.netlog_fifo = None
        # Legacy netlog
        netlog_file = os.path.join(task['dir'], task['prefix']) + '_netlog.txt'
        if os.path.isfile(netlog_file):
            if self.job.get('discard_test_archive'):
                try:
                    os.remove(netlog_file)
                except Exception:
                    pass
            else:
                netlog_gzip = netlog_file + '.gz'
                with open(netlog_file, 'rb') as f_in:
                    with gzip.open(netlog_gzip, 'wb', self.job.get('gzip_level', 7)) as f_out:
                        shutil.copyfileobj(f_in, f_out)
                if os.path.isfile(netlog_gzip):
                    os.remove(netlog_file)

    def setup_prefs(self, profile_dir):
        """Install our base set of preferences"""
        src = os.path.join(os.path.abspath(os.path.dirname(__file__)),
                           'support', 'chrome', 'prefs.json')
        dest_dir = os.path.join(profile_dir, 'Default')
        try:
            os.makedirs(dest_dir)
            shutil.copy(src, os.path.join(dest_dir, 'Preferences'))
        except Exception:
            pass

    def install_policy(self):
        """Install the required policy list once per process (Linux only right now)"""
        if platform.system() == "Linux":
            with ChromeDesktop._policy_lock:
                chrome_policy = '/etc/opt/chrome/policies/managed/wpt_policy.json'
                chromium_policy = '/etc/chromium/policies/managed/wpt_policy.json'
                if ChromeDesktop._policy_installed and os.path.isfile(chrome_policy):
                    return
                subprocess.call(['sudo', 'mkdir', '-p', '/etc/opt/chrome/policies/managed'])
                subprocess.call(['sudo', 'chmod', '-w', '/etc/opt/chrome/policies/managed'])
                subprocess.call(['sudo', 'mkdir', '-p', '/etc/chromium/policies/managed'])
                subprocess.call(['sudo', 'chmod', '-w', '/etc/chromium/policies/managed'])
                src = os.path.join(os.path.abspath(os.path.dirname(__file__)),
                                   'support', 'chrome', 'wpt_policy.json')
                subprocess.call(['sudo', 'cp', src, chrome_policy])
                subprocess.call(['sudo', 'cp', src, chromium_policy])
                ChromeDesktop._policy_installed = True
                if not ChromeDesktop._policy_atexit_registered:
                    atexit.register(ChromeDesktop._cleanup_policy)
                    ChromeDesktop._policy_atexit_registered = True

    @classmethod
    def _cleanup_policy(cls):
        """Remove the installed policy on process exit"""
        if platform.system() == "Linux":
            with cls._policy_lock:
                if cls._policy_installed:
                    subprocess.call(['sudo', 'rm', '-f', '/etc/opt/chrome/policies/managed/wpt_policy.json'])
                    subprocess.call(['sudo', 'rm', '-f', '/etc/chromium/policies/managed/wpt_policy.json'])
                    cls._policy_installed = False

    def remove_policy(self):
        """Remove the installed policy"""
        if platform.system() == "Linux":
            with ChromeDesktop._policy_lock:
                subprocess.call(['sudo', 'rm', '-f', '/etc/opt/chrome/policies/managed/wpt_policy.json'])
                subprocess.call(['sudo', 'rm', '-f', '/etc/chromium/policies/managed/wpt_policy.json'])
                ChromeDesktop._policy_installed = False

    def on_start_recording(self, task):
        """Notification that we are about to start an operation that needs to be recorded"""
        DesktopBrowser.on_start_recording(self, task)
        if self.use_screen_recording and task is not None:
            task.pop('video_file', None)
            if self.devtools is not None and not self.must_exit and \
                    task.get('log_data') and not self.job['disable_video']:
                self.profile_start('chrome.start_video')
                if task['navigated']:
                    self.execute_js(SET_ORANGE)
                    time.sleep(1)
                video_file = os.path.join(task['dir'], task['prefix']) + '_video.mp4'
                fps = int(self.job['fps']) if self.job.get('fps') else None
                max_width = int(task['width']) if task.get('width') else None
                max_height = int(task['height']) if task.get('height') else None
                if self.devtools.start_screen_recording(max_width=max_width,
                                                        max_height=max_height,
                                                        frame_rate=fps,
                                                        audio=False):
                    task['video_file'] = video_file
                self.profile_end('chrome.start_video')
        with self.netlog_lock:
            self.netlog_event_count = 0
            if self.netlog_fp:
                if 'netlog' in self.job and self.job['netlog'] and not self.job.get('discard_test_archive'):
                    netlog_file = os.path.join(task['dir'], task['prefix']) + '_netlog.txt.gz'
                    self.netlog_out = gzip.open(netlog_file, 'wt', compresslevel=7, encoding='utf-8')
                self.netlog = Netlog()

                # set up the callbacks (these will happen on a background thread)
                if self.devtools is not None:
                    self.netlog.on_request_created = self.devtools.on_netlog_request_created                     # (request_id, request_info)
                    self.netlog.on_request_headers_sent = self.devtools.on_netlog_request_headers_sent           # (request_id, request_headers)
                    self.netlog.on_response_headers_received = self.devtools.on_netlog_response_headers_received # (request_id, response_headers)
                    self.netlog.on_response_bytes_received = self.devtools.on_netlog_response_bytes_received     # (request_id, filtered_bytes)
                    self.netlog.on_update_dns_lookup = self.devtools.on_netlog_update_dns_lookup                 # (dns_id, info)
                    self.netlog.on_request_id_changed = self.devtools.on_request_id_changed                      # (request_id, new_request_id)

                if self.netlog_header:
                    for line in self.netlog_header:
                        if self.netlog_out:
                            self.netlog_out.write(line)
                            self.netlog_out.write("\n")
                        if line.startswith('{"constants":'):
                            raw = json.loads(line.strip(', ') + '}')
                            if raw and 'constants' in raw:
                                self.netlog.set_constants(raw['constants'])
        DevtoolsBrowser.on_start_recording(self, task)

    def on_stop_capture(self, task):
        """Do any quick work to stop things that are capturing data"""
        DesktopBrowser.on_stop_capture(self, task)
        if self.use_screen_recording and self.devtools is not None:
            self.profile_start('chrome.stop_video')
            video_file = task.get('video_file') if task is not None else None
            if not self.devtools.stop_screen_recording(video_file) and task is not None:
                task.pop('video_file', None)
            self.profile_end('chrome.stop_video')
        DevtoolsBrowser.on_stop_capture(self, task)

    def on_stop_recording(self, task):
        """Notification that we are about to stop an operation that needs to be recorded"""
        DesktopBrowser.on_stop_recording(self, task)
        with self.netlog_lock:
            # close out the netlog output
            if self.netlog_out:
                self.netlog_out.write("\n]}")
                self.netlog_out.close()
                self.netlog_out = None
            # Write out the netlog requests
            if self.netlog:
                requests = self.netlog.get_requests()
                self.netlog = None
                if requests is not None and len(requests):
                    netlog_requests = os.path.join(task['dir'], task['prefix']) + '_netlog_requests.json.gz'
                    with gzip.open(netlog_requests, 'wt', compresslevel=self.job.get('gzip_level', 7), encoding='utf-8') as outfile:
                        json.dump(requests, outfile)
        DevtoolsBrowser.on_stop_recording(self, task)

    def on_start_processing(self, task):
        """Start any processing of the captured data"""
        DesktopBrowser.on_start_processing(self, task)
        DevtoolsBrowser.on_start_processing(self, task)

    def wait_for_processing(self, task):
        """Wait for any background processing threads to finish"""
        DevtoolsBrowser.wait_for_processing(self, task)
        DesktopBrowser.wait_for_processing(self, task)
