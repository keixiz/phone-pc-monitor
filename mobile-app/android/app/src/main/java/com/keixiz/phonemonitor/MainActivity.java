package com.keixiz.phonemonitor;

import android.os.Bundle;
import com.getcapacitor.BridgeActivity;

/**
 * Capacitor 入口 Activity。控制台页面由电脑端提供：
 * 首次打开显示 mobile-app/www/index.html 的设置页，填好电脑端
 * 局域网地址后，WebView 直接跳转到电脑端的控制台（带 token
 * 自动登录），后续打开自动进上次保存的地址。
 */
public class MainActivity extends BridgeActivity {
    @Override
    public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
    }
}
