package com.example.gsiai;

import com.example.gsiai.config.AiContractProperties;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.context.properties.EnableConfigurationProperties;

@SpringBootApplication
@EnableConfigurationProperties(AiContractProperties.class)
public class GsiAiSseSampleApplication {

    public static void main(String[] args) {
        SpringApplication.run(GsiAiSseSampleApplication.class, args);
    }
}
