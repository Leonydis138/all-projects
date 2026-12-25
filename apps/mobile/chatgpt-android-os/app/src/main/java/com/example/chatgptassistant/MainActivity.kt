package com.example.chatgptassistant

import android.os.Bundle
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity

/**
 * Secure starter shell.
 *
 * Provider credentials must never be embedded in an Android application.
 * Chat requests remain disabled until an authenticated server-side gateway
 * and user-session flow are configured for this application.
 */
class MainActivity : AppCompatActivity() {
    private lateinit var inputText: EditText
    private lateinit var outputText: TextView
    private lateinit var sendButton: Button

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        inputText = findViewById(R.id.inputText)
        outputText = findViewById(R.id.outputText)
        sendButton = findViewById(R.id.sendButton)

        outputText.text = "Connect an authenticated ATLAS AI gateway to enable chat."
        sendButton.setOnClickListener {
            val prompt = inputText.text.toString().trim()
            outputText.text = if (prompt.isEmpty()) {
                "Enter a message first."
            } else {
                "Chat is unavailable until the authenticated server-side gateway is configured. No provider key is stored in this app."
            }
        }
    }
}
